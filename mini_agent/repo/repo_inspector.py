"""First look at the target repo: files, docs, language and which allowed test command to use."""

import json
import shutil
from pathlib import Path

from mini_agent.models import RepoContext
from mini_agent.repo.tools import ToolError, read_text, truncate_middle

PYTHON_MARKER_FILES = ["pyproject.toml", "setup.py", "setup.cfg", "requirements.txt", "pytest.ini", "tox.ini"]
JS_EXTENSIONS = [".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs"]
AGENT_DOC_FILES = ["AGENTS.md", "CLAUDE.md", "CONTRIBUTING.md"]
NPM_PLACEHOLDER_TEST = "no test specified"

# How the test command gets chosen:
#   detected             - repo_inspector picked one from the allowed list
#   pick_from_list       - Python/JS repo, but unclear which; the model picks from the allowed list
#   suggest_and_confirm  - other language; the model suggests any command, the user must confirm it
DETECTED = "detected"
PICK_FROM_LIST = "pick_from_list"
SUGGEST_AND_CONFIRM = "suggest_and_confirm"

# Tried in order; the first whose program is on PATH and is allowed wins.
PYTHON_TEST_COMMANDS = [
    ("python", "python -m pytest"),
    ("python3", "python3 -m pytest"),
    ("pytest", "pytest"),
]


def inspect_repo(workspace, allowed_commands, max_output_chars):
    files = workspace.list_repo_files()
    root_files = []
    for relative_path in files:
        if "/" not in relative_path:
            root_files.append(relative_path)

    has_python = looks_like_python(files, root_files)
    has_js_files = looks_like_javascript(files, root_files)
    has_npm_tests = has_real_npm_test_script(workspace)

    language = pick_language(has_python, has_js_files)
    test_command, reason = pick_test_command(has_python, has_npm_tests, allowed_commands)
    command_choice = pick_command_choice(test_command, language)

    return RepoContext(
        root=str(workspace.root),
        language=language,
        test_command=test_command,
        test_command_reason=reason,
        command_choice=command_choice,
        files=files,
        docs=read_docs(workspace, root_files, max_output_chars),
    )


def looks_like_python(files, root_files):
    for name in PYTHON_MARKER_FILES:
        if name in root_files:
            return True
    for relative_path in files:
        if relative_path.endswith(".py"):
            return True
    return False


def looks_like_javascript(files, root_files):
    if "package.json" in root_files:
        return True
    for relative_path in files:
        if Path(relative_path).suffix in JS_EXTENSIONS:
            return True
    return False


def has_real_npm_test_script(workspace):
    """True if package.json defines a test script other than npm's placeholder."""
    package_file = workspace.root / "package.json"
    if not package_file.is_file():
        return False
    try:
        package = json.loads(read_text(package_file))
    except (ToolError, json.JSONDecodeError):
        return False
    if not isinstance(package, dict):
        return False
    scripts = package.get("scripts")
    if not isinstance(scripts, dict):
        return False
    test_script = scripts.get("test")
    if not isinstance(test_script, str) or not test_script.strip():
        return False
    return NPM_PLACEHOLDER_TEST not in test_script


def pick_language(has_python, has_js_files):
    if has_python and has_js_files:
        return "mixed"
    if has_python:
        return "python"
    if has_js_files:
        return "javascript"
    return "unknown"


def pick_test_command(has_python, has_npm_tests, allowed_commands):
    """Return (command or None, reason). None means the model picks from the allowed list."""
    if has_python and has_npm_tests:
        return None, "Both Python files and an npm test script found; the model will choose."

    if has_npm_tests:
        if "npm test" in allowed_commands:
            return "npm test", "package.json has a test script."
        return None, "package.json has a test script, but 'npm test' is not allowed."

    if has_python:
        for program, command in PYTHON_TEST_COMMANDS:
            if command in allowed_commands and shutil.which(program):
                return command, f"Python repo; '{program}' found on PATH."
        return None, "Python repo, but no allowed pytest command's program was found on PATH."

    return None, "Not a Python or npm-tested repo; the model will suggest a command for you to confirm."


def pick_command_choice(test_command, language):
    if test_command:
        return DETECTED
    if language in ("python", "javascript", "mixed"):
        return PICK_FROM_LIST
    return SUGGEST_AND_CONFIRM


def is_doc_file(name):
    return name.upper().startswith("README") or name in AGENT_DOC_FILES


def read_docs(workspace, root_files, max_output_chars):
    docs = {}
    for name in root_files:
        if not is_doc_file(name):
            continue
        try:
            text = read_text(workspace.resolve_path(name))
        except ToolError:
            continue  # binary file named like a doc
        docs[name] = truncate_middle(text, max_output_chars)[0]
    return docs


def format_repo_context(context, max_output_chars):
    """Text version of the context for the model's first message."""
    file_list = truncate_middle("\n".join(context.files), max_output_chars)[0]
    if context.test_command:
        test_line = f"Test command: {context.test_command} ({context.test_command_reason})"
    else:
        test_line = f"Test command: not chosen ({context.test_command_reason})"

    sections = [
        f"Repository: {context.root}",
        f"Language: {context.language}",
        test_line,
        "",
        f"Files ({len(context.files)}):",
        file_list,
    ]
    for name, text in context.docs.items():
        sections.append("")
        sections.append(f"--- {name} ---")
        sections.append(text)
    return "\n".join(sections)
