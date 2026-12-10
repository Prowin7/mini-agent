import subprocess
import sys

import pytest

from mini_agent.repo.command_runner import CommandRunner
from mini_agent.knowledge.memory import RepoMemory
from mini_agent.models import Skill
from mini_agent.repo.tools import Tools, truncate_middle
from mini_agent.repo.workspace import Workspace

PYTHON = sys.executable
PASSING_COMMAND = f"{PYTHON} -c \"print('all good')\""
MISSING_PROGRAM = "definitely-not-a-real-program-xyz"


def git(repo, *args):
    subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True)


@pytest.fixture
def repo(tmp_path):
    repo_path = tmp_path / "repo"
    repo_path.mkdir()
    git(repo_path, "init")
    (repo_path / "calc.py").write_text("def divide(a, b):\n    return a / b\n")
    (repo_path / "tests").mkdir()
    (repo_path / "tests" / "test_calc.py").write_text("from calc import divide\n")
    (repo_path / ".gitignore").write_text("ignored/\n")
    (repo_path / "ignored").mkdir()
    (repo_path / "ignored" / "junk.py").write_text("divide = 1\n")
    (repo_path / ".env").write_text("SECRET=1\n")
    return repo_path


def make_tools(repo, max_output_chars=10_000):
    workspace = Workspace(repo)
    runner = CommandRunner(repo, [PASSING_COMMAND, MISSING_PROGRAM], timeout_seconds=10)
    return Tools(workspace, runner, max_output_chars)


def run(tools, name, arguments, plan_phase=False):
    return tools.execute(name, arguments, plan_phase)


# --- phases and argument checks ---

def test_plan_phase_offers_only_read_tools(repo):
    names = []
    for spec in make_tools(repo).specs(plan_phase=True):
        names.append(spec.name)
    assert names == ["list_files", "search", "read_file"]


def test_edit_phase_offers_all_tools(repo):
    assert len(make_tools(repo).specs(plan_phase=False)) == 6


def test_write_tools_refused_in_plan_phase(repo):
    result = run(make_tools(repo), "edit_file", {"path": "calc.py", "old_text": "a", "new_text": "b"}, plan_phase=True)
    assert not result.ok
    assert "not allowed during planning" in result.output


def test_unknown_tool(repo):
    result = run(make_tools(repo), "delete_everything", {})
    assert not result.ok


def test_missing_argument(repo):
    result = run(make_tools(repo), "read_file", {})
    assert "missing argument 'path'" in result.output


def test_unknown_argument(repo):
    result = run(make_tools(repo), "read_file", {"path": "calc.py", "mode": "x"})
    assert "unknown argument 'mode'" in result.output


def test_wrong_argument_type(repo):
    result = run(make_tools(repo), "read_file", {"path": "calc.py", "start_line": "1"})
    assert "must be an integer" in result.output


# --- list_files and search ---

def test_list_files_skips_gitignored_and_secret_files(repo):
    output = run(make_tools(repo), "list_files", {}).output
    assert "calc.py" in output
    assert "tests/test_calc.py" in output
    assert "ignored/junk.py" not in output
    assert ".env" not in output


def test_list_files_in_subfolder(repo):
    assert run(make_tools(repo), "list_files", {"path": "tests"}).output == "tests/test_calc.py"


def test_list_files_outside_repo_refused(repo):
    result = run(make_tools(repo), "list_files", {"path": ".."})
    assert not result.ok
    assert "outside" in result.output


def test_search_finds_matches_with_line_numbers(repo):
    output = run(make_tools(repo), "search", {"pattern": r"def divide"}).output
    assert output == "calc.py:1: def divide(a, b):"


def test_search_skips_ignored_files(repo):
    output = run(make_tools(repo), "search", {"pattern": "divide"}).output
    assert "ignored/junk.py" not in output


def test_search_invalid_regex(repo):
    result = run(make_tools(repo), "search", {"pattern": "("})
    assert not result.ok
    assert "Invalid regex" in result.output


# --- read_file ---

def test_read_file_with_line_numbers(repo):
    output = run(make_tools(repo), "read_file", {"path": "calc.py"}).output
    assert output == "    1 | def divide(a, b):\n    2 |     return a / b"


def test_read_file_range(repo):
    output = run(make_tools(repo), "read_file", {"path": "calc.py", "start_line": 2, "end_line": 2}).output
    assert output == "    2 |     return a / b"


def test_read_file_invalid_range(repo):
    result = run(make_tools(repo), "read_file", {"path": "calc.py", "start_line": 0})
    assert not result.ok


def test_read_missing_file(repo):
    assert "not found" in run(make_tools(repo), "read_file", {"path": "nope.py"}).output


def test_read_secret_file_refused(repo):
    assert "secret" in run(make_tools(repo), "read_file", {"path": ".env"}).output


def test_read_binary_file_refused(repo):
    (repo / "image.bin").write_bytes(b"\xff\xfe\x00\x01")
    assert "not UTF-8" in run(make_tools(repo), "read_file", {"path": "image.bin"}).output


# --- edit_file and write_file ---

def test_edit_file_replaces_unique_text(repo):
    arguments = {"path": "calc.py", "old_text": "return a / b", "new_text": "return a // b"}
    assert run(make_tools(repo), "edit_file", arguments).ok
    assert (repo / "calc.py").read_text() == "def divide(a, b):\n    return a // b\n"


def test_edit_file_text_not_found(repo):
    arguments = {"path": "calc.py", "old_text": "    2 |     return a / b", "new_text": "x"}
    result = run(make_tools(repo), "edit_file", arguments)
    assert not result.ok
    assert "not found" in result.output


def test_edit_file_ambiguous_text(repo):
    (repo / "dup.py").write_text("x = 1\nx = 1\n")
    result = run(make_tools(repo), "edit_file", {"path": "dup.py", "old_text": "x = 1", "new_text": "x = 2"})
    assert "appears 2 times" in result.output
    assert (repo / "dup.py").read_text() == "x = 1\nx = 1\n"


def test_edit_file_keeps_windows_line_endings(repo):
    (repo / "win.py").write_bytes(b"a = 1\r\nb = 2\r\n")
    arguments = {"path": "win.py", "old_text": "a = 1\nb = 2", "new_text": "a = 1\nb = 3"}
    assert run(make_tools(repo), "edit_file", arguments).ok
    assert (repo / "win.py").read_bytes() == b"a = 1\r\nb = 3\r\n"


def test_edit_missing_file_suggests_write_file(repo):
    result = run(make_tools(repo), "edit_file", {"path": "new.py", "old_text": "a", "new_text": "b"})
    assert "write_file" in result.output


def test_write_file_creates_new_file_and_folders(repo):
    assert run(make_tools(repo), "write_file", {"path": "pkg/new.py", "content": "x = 1\n"}).ok
    assert (repo / "pkg" / "new.py").read_text() == "x = 1\n"


def test_write_file_refuses_existing_file(repo):
    result = run(make_tools(repo), "write_file", {"path": "calc.py", "content": "oops"})
    assert "already exists" in result.output
    assert (repo / "calc.py").read_text().startswith("def divide")


def test_write_file_into_git_dir_refused(repo):
    result = run(make_tools(repo), "write_file", {"path": ".git/hooks/evil", "content": "x"})
    assert not result.ok


# --- run_command ---

def test_run_command_returns_output_and_evidence(repo):
    result = run(make_tools(repo), "run_command", {"command": PASSING_COMMAND})
    assert result.ok
    assert "exit code: 0" in result.output
    assert "all good" in result.output
    assert result.command_result.exit_code == 0


def test_run_command_not_allowed(repo):
    result = run(make_tools(repo), "run_command", {"command": "rm -rf /"})
    assert not result.ok
    assert "allowlist" in result.output


def test_run_command_missing_program_is_not_ok(repo):
    result = run(make_tools(repo), "run_command", {"command": MISSING_PROGRAM})
    assert not result.ok
    assert "Could not start" in result.output


# --- truncation ---

def test_truncate_keeps_head_and_tail():
    text, truncated = truncate_middle("A" * 50 + "B" * 50, 20)
    assert truncated
    assert text.startswith("A" * 10)
    assert text.endswith("B" * 10)
    assert "[80 chars cut]" in text


def test_short_text_not_truncated():
    assert truncate_middle("short", 20) == ("short", False)


def test_long_tool_output_is_truncated(repo):
    (repo / "big.py").write_text("x = 1\n" * 5000)
    result = run(make_tools(repo, max_output_chars=200), "read_file", {"path": "big.py"})
    assert result.truncated
    assert len(result.output) < 300


# --- skills ---

SKILL = Skill(name="fix-it", description="How to fix it.", body="Step one.")


def make_tools_with_skill(repo):
    workspace = Workspace(repo)
    runner = CommandRunner(repo, [PASSING_COMMAND], timeout_seconds=10)
    return Tools(workspace, runner, 10_000, [SKILL])


def test_load_skill_offered_in_both_phases_only_when_skills_exist(repo):
    for plan_phase in (True, False):
        names = []
        for spec in make_tools_with_skill(repo).specs(plan_phase):
            names.append(spec.name)
        assert "load_skill" in names
    for spec in make_tools(repo).specs(plan_phase=False):
        assert spec.name != "load_skill"


def test_load_skill_returns_the_body_in_plan_phase(repo):
    result = run(make_tools_with_skill(repo), "load_skill", {"name": "fix-it"}, plan_phase=True)
    assert result.ok
    assert result.output == "Skill fix-it:\nStep one."


def test_unknown_skill_lists_the_available_ones(repo):
    result = run(make_tools_with_skill(repo), "load_skill", {"name": "nope"})
    assert not result.ok
    assert "No skill named 'nope'. Available: fix-it." in result.output


def test_load_skill_without_skills_is_an_unknown_tool(repo):
    result = run(make_tools(repo), "load_skill", {"name": "fix-it"})
    assert not result.ok
    assert "unknown tool" in result.output


# --- memory ---

def make_tools_with_memory(repo, tmp_path):
    workspace = Workspace(repo)
    runner = CommandRunner(repo, [PASSING_COMMAND], timeout_seconds=10)
    memory = RepoMemory(tmp_path / "memory" / "repo.md", lambda text: text, 3, 10)
    return Tools(workspace, runner, 10_000, (), memory)


def spec_names(tools, plan_phase):
    names = []
    for spec in tools.specs(plan_phase):
        names.append(spec.name)
    return names


def test_save_note_offered_only_outside_plan_phase_and_only_with_memory(repo, tmp_path):
    tools = make_tools_with_memory(repo, tmp_path)
    assert "save_note" not in spec_names(tools, plan_phase=True)
    assert "save_note" in spec_names(tools, plan_phase=False)
    assert "save_note" not in spec_names(make_tools(repo), plan_phase=False)


def test_save_note_refused_in_plan_phase(repo, tmp_path):
    result = run(make_tools_with_memory(repo, tmp_path), "save_note", {"text": "hi"}, plan_phase=True)
    assert not result.ok
    assert "not allowed during planning" in result.output


def test_save_note_saves_and_rejections_go_back_to_the_model(repo, tmp_path):
    tools = make_tools_with_memory(repo, tmp_path)
    saved = run(tools, "save_note", {"text": "tests are in tests/"})
    assert saved.ok
    assert "Saved note:" in saved.output
    rejected = run(tools, "save_note", {"text": "x" * 300})
    assert not rejected.ok
    assert "limit is 200" in rejected.output
