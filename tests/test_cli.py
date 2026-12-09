import pytest

from mini_agent import cli
from mini_agent.models import RunResult
from mini_agent.workspace import WorkspaceError

FAKE_KEY = "sk-test-not-a-real-key"


@pytest.fixture
def git_repo(tmp_path):
    (tmp_path / ".git").mkdir()
    return tmp_path


@pytest.fixture
def valid_env(monkeypatch):
    # Never read the developer's real .env during tests.
    monkeypatch.setattr(cli, "load_env_file", lambda: None)
    monkeypatch.setenv("MINI_AGENT_PROVIDER", "anthropic")
    monkeypatch.setenv("MINI_AGENT_MODEL", "some-model")
    monkeypatch.setenv("ANTHROPIC_API_KEY", FAKE_KEY)


def make_result(status):
    return RunResult(
        status=status,
        plan={},
        test_command="python -m pytest",
        test_command_note="detected",
        test_runs=(),
        repair_attempts=0,
        tool_calls_used=4,
        questions_and_answers=(),
        model_summary="",
        branch="agent/fix-the-bug",
        commit="abc123",
        text_log="logs/run.log",
        report="# Mini-agent report\n- Status: **done**\n",
        report_path="logs/run-report.md",
    )


@pytest.fixture
def fake_run(monkeypatch):
    """Replace the real agent run; records the arguments it was called with."""
    calls = []

    def fake_run_agent(repo_path, task, config, interactive):
        calls.append({"repo_path": repo_path, "task": task, "interactive": interactive})
        return make_result(fake_run_agent.status)

    fake_run_agent.status = "done"
    monkeypatch.setattr(cli, "run_agent", fake_run_agent)
    return fake_run_agent, calls


def test_valid_run_prints_result_without_key(git_repo, valid_env, fake_run, capsys):
    exit_code = cli.main([str(git_repo), "fix the bug"])
    output = capsys.readouterr()
    assert exit_code == cli.EXIT_OK
    assert "Status: **done**" in output.out
    assert "logs/run-report.md" in output.out
    assert fake_run[1][0]["task"] == "fix the bug"
    assert fake_run[1][0]["interactive"] is True
    assert FAKE_KEY not in output.out
    assert FAKE_KEY not in output.err


def test_non_interactive_flag(git_repo, valid_env, fake_run):
    cli.main([str(git_repo), "fix the bug", "--non-interactive"])
    assert fake_run[1][0]["interactive"] is False


@pytest.mark.parametrize("status", ["tests_failing", "old_failures_remain", "unverified"])
def test_run_not_done_exits_with_not_done(git_repo, valid_env, fake_run, status):
    fake_run[0].status = status
    assert cli.main([str(git_repo), "fix the bug"]) == cli.EXIT_NOT_DONE


def test_workspace_refusal_is_reported(git_repo, valid_env, monkeypatch, capsys):
    def refuse(repo_path, task, config, interactive):
        raise WorkspaceError("Repository has uncommitted or untracked changes")

    monkeypatch.setattr(cli, "run_agent", refuse)
    exit_code = cli.main([str(git_repo), "fix the bug"])
    assert exit_code == cli.EXIT_NOT_DONE
    assert "uncommitted" in capsys.readouterr().err


def test_missing_repo_path(tmp_path, valid_env, capsys):
    exit_code = cli.main([str(tmp_path / "missing"), "fix the bug"])
    assert exit_code == cli.EXIT_USAGE_ERROR
    assert "does not exist" in capsys.readouterr().err


def test_repo_path_is_a_file(tmp_path, valid_env, capsys):
    file_path = tmp_path / "file.txt"
    file_path.write_text("x")
    exit_code = cli.main([str(file_path), "fix the bug"])
    assert exit_code == cli.EXIT_USAGE_ERROR
    assert "not a directory" in capsys.readouterr().err


def test_not_a_git_repo(tmp_path, valid_env, capsys):
    exit_code = cli.main([str(tmp_path), "fix the bug"])
    assert exit_code == cli.EXIT_USAGE_ERROR
    assert "git" in capsys.readouterr().err


def test_empty_task(git_repo, valid_env, capsys):
    exit_code = cli.main([str(git_repo), "   "])
    assert exit_code == cli.EXIT_USAGE_ERROR
    assert "Task must not be empty" in capsys.readouterr().err


def test_missing_arguments_exit_with_usage_error():
    with pytest.raises(SystemExit) as exit_info:
        cli.main([])
    assert exit_info.value.code == cli.EXIT_USAGE_ERROR


def test_config_error(git_repo, valid_env, monkeypatch, capsys):
    monkeypatch.delenv("ANTHROPIC_API_KEY")
    exit_code = cli.main([str(git_repo), "fix the bug"])
    assert exit_code == cli.EXIT_CONFIG_ERROR
    assert "ANTHROPIC_API_KEY" in capsys.readouterr().err
