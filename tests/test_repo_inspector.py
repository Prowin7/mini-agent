import json
import subprocess

import pytest

from mini_agent.repo import repo_inspector
from mini_agent.config import ALLOWED_COMMANDS
from mini_agent.repo.repo_inspector import format_repo_context, inspect_repo
from mini_agent.repo.workspace import Workspace

ALL_PROGRAMS = ["python", "python3", "pytest"]


@pytest.fixture
def repo(tmp_path):
    repo_path = tmp_path / "repo"
    repo_path.mkdir()
    subprocess.run(["git", "init"], cwd=repo_path, check=True, capture_output=True)
    return repo_path


@pytest.fixture
def programs_on_path(monkeypatch):
    """Control which programs shutil.which reports, so tests don't depend on this machine."""
    available = list(ALL_PROGRAMS)

    def fake_which(program):
        if program in available:
            return f"/usr/bin/{program}"
        return None

    monkeypatch.setattr(repo_inspector.shutil, "which", fake_which)
    return available


def write_package_json(repo, test_script):
    package = {"name": "demo", "scripts": {}}
    if test_script is not None:
        package["scripts"]["test"] = test_script
    (repo / "package.json").write_text(json.dumps(package))


def inspect(repo, allowed_commands=ALLOWED_COMMANDS, max_output_chars=10_000):
    return inspect_repo(Workspace(repo), allowed_commands, max_output_chars)


# --- language and test command ---

def test_python_repo_prefers_python_m_pytest(repo, programs_on_path):
    (repo / "calc.py").write_text("x = 1\n")
    context = inspect(repo)
    assert context.language == "python"
    assert context.test_command == "python -m pytest"
    assert context.command_choice == "detected"


def test_falls_back_to_python3_when_python_missing(repo, programs_on_path):
    programs_on_path.remove("python")
    (repo / "calc.py").write_text("x = 1\n")
    assert inspect(repo).test_command == "python3 -m pytest"


def test_falls_back_to_plain_pytest(repo, programs_on_path):
    programs_on_path.remove("python")
    programs_on_path.remove("python3")
    (repo / "calc.py").write_text("x = 1\n")
    assert inspect(repo).test_command == "pytest"


def test_no_python_program_leaves_command_empty(repo, programs_on_path):
    programs_on_path.clear()
    (repo / "calc.py").write_text("x = 1\n")
    context = inspect(repo)
    assert context.test_command is None
    assert "PATH" in context.test_command_reason


def test_command_must_be_in_allowed_list(repo, programs_on_path):
    (repo / "calc.py").write_text("x = 1\n")
    assert inspect(repo, allowed_commands=("pytest",)).test_command == "pytest"


def test_python_marker_file_without_py_files(repo, programs_on_path):
    (repo / "pyproject.toml").write_text("[project]\nname='x'\n")
    assert inspect(repo).language == "python"


def test_js_repo_with_test_script(repo, programs_on_path):
    write_package_json(repo, "jest")
    (repo / "index.js").write_text("module.exports = 1\n")
    context = inspect(repo)
    assert context.language == "javascript"
    assert context.test_command == "npm test"


def test_npm_placeholder_test_script_is_ignored(repo, programs_on_path):
    write_package_json(repo, 'echo "Error: no test specified" && exit 1')
    context = inspect(repo)
    assert context.language == "javascript"
    assert context.test_command is None


def test_invalid_package_json_is_ignored(repo, programs_on_path):
    (repo / "package.json").write_text("{not json")
    assert inspect(repo).test_command is None


def test_mixed_repo_lets_model_pick(repo, programs_on_path):
    write_package_json(repo, "jest")
    (repo / "calc.py").write_text("x = 1\n")
    context = inspect(repo)
    assert context.language == "mixed"
    assert context.test_command is None
    assert "model will choose" in context.test_command_reason
    assert context.command_choice == "pick_from_list"


def test_empty_repo_is_unknown(repo, programs_on_path):
    context = inspect(repo)
    assert context.language == "unknown"
    assert context.test_command is None
    assert context.command_choice == "suggest_and_confirm"


def test_other_language_needs_user_confirmation(repo, programs_on_path):
    (repo / "go.mod").write_text("module demo\n")
    (repo / "main.go").write_text("package main\n")
    context = inspect(repo)
    assert context.test_command is None
    assert context.command_choice == "suggest_and_confirm"
    assert "confirm" in context.test_command_reason


def test_python_without_program_picks_from_list(repo, programs_on_path):
    programs_on_path.clear()
    (repo / "calc.py").write_text("x = 1\n")
    assert inspect(repo).command_choice == "pick_from_list"


# --- docs and files ---

def test_reads_readme_and_agent_docs_at_root_only(repo, programs_on_path):
    (repo / "README.md").write_text("# Demo\n")
    (repo / "AGENTS.md").write_text("Use tabs.\n")
    (repo / "notes.md").write_text("not a doc\n")
    (repo / "sub").mkdir()
    (repo / "sub" / "README.md").write_text("nested\n")
    docs = inspect(repo).docs
    assert sorted(docs) == ["AGENTS.md", "README.md"]
    assert docs["AGENTS.md"] == "Use tabs.\n"


def test_long_doc_is_truncated(repo, programs_on_path):
    (repo / "README.md").write_text("x" * 500)
    docs = inspect(repo, max_output_chars=100).docs
    assert "chars cut" in docs["README.md"]


def test_files_skip_gitignored_and_secrets(repo, programs_on_path):
    (repo / ".gitignore").write_text("build/\n")
    (repo / "build").mkdir()
    (repo / "build" / "out.py").write_text("x\n")
    (repo / ".env").write_text("KEY=1\n")
    (repo / "app.py").write_text("x\n")
    assert inspect(repo).files == [".gitignore", "app.py"]


def test_format_includes_command_files_and_docs(repo, programs_on_path):
    (repo / "README.md").write_text("Run the tests.\n")
    (repo / "app.py").write_text("x\n")
    text = format_repo_context(inspect(repo), 10_000)
    assert "Language: python" in text
    assert "Test command: python -m pytest" in text
    assert "app.py" in text
    assert "--- README.md ---" in text
    assert "Run the tests." in text
