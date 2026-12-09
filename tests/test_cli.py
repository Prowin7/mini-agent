import pytest

from mini_agent import cli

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


def test_valid_run_prints_summary_without_key(git_repo, valid_env, capsys):
    exit_code = cli.main([str(git_repo), "fix the bug"])
    output = capsys.readouterr()
    assert exit_code == cli.EXIT_OK
    assert "fix the bug" in output.out
    assert "interactive" in output.out
    assert FAKE_KEY not in output.out
    assert FAKE_KEY not in output.err


def test_non_interactive_flag(git_repo, valid_env, capsys):
    cli.main([str(git_repo), "fix the bug", "--non-interactive"])
    assert "non-interactive" in capsys.readouterr().out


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
