"""Tools the model can call. Every path goes through workspace; every command through command_runner.

Tool failures are returned as ToolResult(ok=False) so the model can react; they never crash the run.
"""

import re
from pathlib import Path

from mini_agent.repo.command_runner import CommandNotAllowed
from mini_agent.knowledge.memory import NoteRejected
from mini_agent.models import ToolResult, ToolSpec
from mini_agent.repo.workspace import WorkspaceError

PLAN_PHASE_TOOLS = ["list_files", "search", "read_file", "load_skill"]
MAX_SEARCH_MATCHES = 200
MAX_SEARCH_LINE_CHARS = 300
MAX_SEARCH_FILE_BYTES = 1_000_000


class ToolError(Exception):
    """A tool could not do what was asked; the message is shown to the model."""


TOOL_SPECS = [
    ToolSpec(
        name="list_files",
        description="List files in the repository (gitignored files are skipped).",
        parameters={
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Folder to list, relative to repo root. Default: whole repo."},
            },
            "required": [],
        },
    ),
    ToolSpec(
        name="search",
        description="Search file contents with a Python regular expression. Returns file:line: text matches.",
        parameters={
            "type": "object",
            "properties": {
                "pattern": {"type": "string", "description": "Python regex to search for."},
                "path": {"type": "string", "description": "Folder to search, relative to repo root. Default: whole repo."},
            },
            "required": ["pattern"],
        },
    ),
    ToolSpec(
        name="read_file",
        description=(
            "Read a text file. Each line is shown as 'N | text'. The 'N | ' prefix is NOT part of the file: "
            "never include it in edit_file text. Use start_line/end_line for big files."
        ),
        parameters={
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "File path relative to repo root."},
                "start_line": {"type": "integer", "description": "First line to show (1-based). Optional."},
                "end_line": {"type": "integer", "description": "Last line to show (inclusive). Optional."},
            },
            "required": ["path"],
        },
    ),
    ToolSpec(
        name="edit_file",
        description=(
            "Replace old_text with new_text in an existing file. old_text must match the file exactly "
            "(including indentation) and appear exactly once; add surrounding lines to make it unique."
        ),
        parameters={
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "File path relative to repo root."},
                "old_text": {"type": "string", "description": "Exact text to replace."},
                "new_text": {"type": "string", "description": "Replacement text."},
            },
            "required": ["path", "old_text", "new_text"],
        },
    ),
    ToolSpec(
        name="write_file",
        description="Create a NEW file with the given content. Fails if the file already exists; use edit_file for changes.",
        parameters={
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "New file path relative to repo root."},
                "content": {"type": "string", "description": "Full file content."},
            },
            "required": ["path", "content"],
        },
    ),
    ToolSpec(
        name="run_command",
        description="Run an allowed check command (e.g. the test command) in the repo root and return its output.",
        parameters={
            "type": "object",
            "properties": {
                "command": {"type": "string", "description": "Command exactly as allowed."},
            },
            "required": ["command"],
        },
    ),
]


# Offered only when at least one skill loaded.
LOAD_SKILL_SPEC = ToolSpec(
    name="load_skill",
    description="Read one skill (a short how-to note) from the skill list.",
    parameters={
        "type": "object",
        "properties": {
            "name": {"type": "string", "description": "Skill name, exactly as in the skill list."},
        },
        "required": ["name"],
    },
)


# Offered only when memory is on, and only outside the plan phase.
SAVE_NOTE_SPEC = ToolSpec(
    name="save_note",
    description=(
        "Save one short note (one line) about this repo for future runs, e.g. how tests run or a quirk "
        "of the code. Never secrets or details of only this task."
    ),
    parameters={
        "type": "object",
        "properties": {
            "text": {"type": "string", "description": "The note, at most 200 characters."},
        },
        "required": ["text"],
    },
)


def truncate_middle(text, max_chars):
    """Keep the start and end of long text. Returns (text, was_truncated)."""
    if len(text) <= max_chars:
        return text, False
    half = max_chars // 2
    cut_count = len(text) - 2 * half
    return text[:half] + f"\n... [{cut_count} chars cut] ...\n" + text[-half:], True


def read_text(file_path):
    """Read a file exactly as stored (keeps \\r\\n line endings). Raises ToolError for binary files."""
    try:
        with open(file_path, encoding="utf-8", newline="") as file:
            return file.read()
    except UnicodeDecodeError:
        raise ToolError("File is not UTF-8 text (binary?).")


def write_text(file_path, content):
    with open(file_path, "w", encoding="utf-8", newline="") as file:
        file.write(content)


def format_command_output(result):
    lines = [f"$ {result.command}"]
    if result.error:
        lines.append(result.error)
    elif result.timed_out:
        lines.append(f"TIMED OUT after {result.duration_seconds:.1f}s (killed)")
    else:
        lines.append(f"exit code: {result.exit_code}")
    lines.append("--- stdout ---")
    lines.append(result.stdout)
    lines.append("--- stderr ---")
    lines.append(result.stderr)
    return "\n".join(lines)


class Tools:
    def __init__(self, workspace, command_runner, max_output_chars, skills=(), memory=None):
        self.workspace = workspace
        self.command_runner = command_runner
        self.max_output_chars = max_output_chars
        self.handlers = {
            "list_files": self.list_files,
            "search": self.search,
            "read_file": self.read_file,
            "edit_file": self.edit_file,
            "write_file": self.write_file,
            "run_command": self.run_command,
        }
        self.skills = {}
        for skill in skills:
            self.skills[skill.name] = skill
        if self.skills:
            self.handlers["load_skill"] = self.load_skill
        self.memory = memory
        if memory is not None:
            self.handlers["save_note"] = self.save_note

    def specs(self, plan_phase):
        """Tool specs to offer the model. The plan phase gets read-only tools only."""
        all_specs = list(TOOL_SPECS)
        if self.skills:
            all_specs.append(LOAD_SKILL_SPEC)
        if self.memory is not None:
            all_specs.append(SAVE_NOTE_SPEC)
        if not plan_phase:
            return all_specs
        allowed_specs = []
        for spec in all_specs:
            if spec.name in PLAN_PHASE_TOOLS:
                allowed_specs.append(spec)
        return allowed_specs

    def execute(self, name, arguments, plan_phase):
        """Run one tool call. Never raises for bad input; returns ok=False with the reason."""
        if name not in self.handlers:
            return ToolResult(ok=False, output=f"Error: unknown tool '{name}'.")
        if plan_phase and name not in PLAN_PHASE_TOOLS:
            return ToolResult(ok=False, output=f"Error: '{name}' is not allowed during planning (read-only).")

        problem = check_arguments(name, arguments)
        if problem:
            return ToolResult(ok=False, output=f"Error: {problem}")

        try:
            output = self.handlers[name](**arguments)
        except (ToolError, WorkspaceError, CommandNotAllowed, NoteRejected) as error:
            return ToolResult(ok=False, output=f"Error: {error}")

        ok = True
        command_result = None
        if name == "run_command":
            command_result = output
            output = format_command_output(command_result)
            ok = not command_result.error  # a failing test still counts as ok; a missing program does not

        shown_output, truncated = truncate_middle(output, self.max_output_chars)
        return ToolResult(ok=ok, output=shown_output, truncated=truncated, command_result=command_result)

    # --- tool implementations ---

    def files_under(self, path):
        folder = self.workspace.resolve_path(path)
        if not folder.is_dir():
            raise ToolError(f"Not a folder: {path}")
        folder_relative = Path(self.workspace.relative(folder))
        matching_files = []
        for relative_path in self.workspace.list_repo_files():
            if Path(relative_path).is_relative_to(folder_relative):
                matching_files.append(relative_path)
        return matching_files

    def load_skill(self, name):
        if name not in self.skills:
            available = ", ".join(sorted(self.skills))
            raise ToolError(f"No skill named '{name}'. Available: {available}.")
        return f"Skill {name}:\n{self.skills[name].body}"

    def save_note(self, text):
        return f"Saved note: {self.memory.add(text)}"

    def list_files(self, path="."):
        files = self.files_under(path)
        if not files:
            return "(no files)"
        return "\n".join(files)

    def search(self, pattern, path="."):
        try:
            regex = re.compile(pattern)
        except re.error as error:
            raise ToolError(f"Invalid regex: {error}")

        matches = []
        for relative_path in self.files_under(path):
            file_path = self.workspace.root / relative_path
            if file_path.stat().st_size > MAX_SEARCH_FILE_BYTES:
                continue
            try:
                content = read_text(file_path)
            except ToolError:
                continue  # skip binary files
            for line_number, line in enumerate(content.splitlines(), start=1):
                if regex.search(line):
                    matches.append(f"{relative_path}:{line_number}: {line[:MAX_SEARCH_LINE_CHARS]}")
                    if len(matches) >= MAX_SEARCH_MATCHES:
                        matches.append(f"... stopped at {MAX_SEARCH_MATCHES} matches; narrow the pattern or path.")
                        return "\n".join(matches)
        if not matches:
            return "(no matches)"
        return "\n".join(matches)

    def read_file(self, path, start_line=None, end_line=None):
        file_path = self.workspace.resolve_path(path)
        if not file_path.is_file():
            raise ToolError(f"File not found: {path}")
        lines = read_text(file_path).splitlines()

        first = 1
        if start_line is not None:
            first = start_line
        last = len(lines)
        if end_line is not None:
            last = end_line
        if first < 1 or last < first:
            raise ToolError(f"Invalid line range {start_line}-{end_line}.")
        if not lines:
            return "(empty file)"

        numbered_lines = []
        for line_number in range(first, min(last, len(lines)) + 1):
            numbered_lines.append(f"{line_number:>5} | {lines[line_number - 1]}")
        if not numbered_lines:
            return f"(file has only {len(lines)} lines)"
        return "\n".join(numbered_lines)

    def edit_file(self, path, old_text, new_text):
        file_path = self.workspace.resolve_path(path)
        if not file_path.is_file():
            raise ToolError(f"File not found: {path}. Use write_file to create new files.")
        if not old_text:
            raise ToolError("old_text must not be empty.")
        if old_text == new_text:
            raise ToolError("old_text and new_text are identical; nothing to change.")

        content = read_text(file_path)
        # Models write \n; match a Windows-style (\r\n) file without changing its line endings.
        if "\r\n" in content and "\r\n" not in old_text:
            old_text = old_text.replace("\n", "\r\n")
            new_text = new_text.replace("\n", "\r\n")
        count = content.count(old_text)
        if count == 0:
            raise ToolError(
                "old_text not found. Copy it exactly from read_file output, without the 'N | ' line prefixes."
            )
        if count > 1:
            raise ToolError(f"old_text appears {count} times; include more surrounding lines so it is unique.")

        write_text(file_path, content.replace(old_text, new_text))
        return f"Edited {path}."

    def write_file(self, path, content):
        file_path = self.workspace.resolve_path(path)
        if file_path.exists():
            raise ToolError(f"{path} already exists. Use edit_file to change existing files.")
        file_path.parent.mkdir(parents=True, exist_ok=True)
        write_text(file_path, content)
        return f"Created {path}."

    def run_command(self, command):
        return self.command_runner.run(command)


def check_arguments(name, arguments):
    """Return a problem description if arguments don't fit the tool's schema, else empty string."""
    if not isinstance(arguments, dict):
        return "arguments must be an object."
    spec = None
    for candidate in TOOL_SPECS + [LOAD_SKILL_SPEC, SAVE_NOTE_SPEC]:
        if candidate.name == name:
            spec = candidate
    allowed_names = spec.parameters["properties"]
    for required_name in spec.parameters["required"]:
        if required_name not in arguments:
            return f"missing argument '{required_name}' for {name}."
    for given_name, value in arguments.items():
        if given_name not in allowed_names:
            return f"unknown argument '{given_name}' for {name}."
        expected_type = allowed_names[given_name]["type"]
        if expected_type == "string" and not isinstance(value, str):
            return f"argument '{given_name}' must be a string."
        if expected_type == "integer" and (isinstance(value, bool) or not isinstance(value, int)):
            return f"argument '{given_name}' must be an integer."
    return ""
