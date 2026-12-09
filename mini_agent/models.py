"""Data objects passed between modules. No logic here.

Settings (Config) and errors stay in the module that owns them.
"""

from dataclasses import dataclass


@dataclass(frozen=True)
class GitSnapshot:
    """State of the target repo before the agent starts. Produced by workspace."""

    branch: str
    head_commit: str


@dataclass(frozen=True)
class CommandResult:
    """Outcome of one command. Produced by command_runner."""

    command: str
    exit_code: int | None  # None when the command never ran or was killed
    stdout: str
    stderr: str
    duration_seconds: float
    timed_out: bool
    error: str = ""  # set when the command could not start (e.g. not installed)


@dataclass(frozen=True)
class RepoContext:
    """First look at the target repo. Produced by repo_inspector, used by agent_loop and verifier."""

    root: str
    language: str  # "python", "javascript", "mixed" or "unknown"
    test_command: str | None  # from the allowed list; None means the model must pick
    test_command_reason: str  # why it was picked (or not), for the log
    command_choice: str  # "detected", "pick_from_list" or "suggest_and_confirm" (see repo_inspector)
    files: list  # repo-relative paths, gitignored and secret files excluded
    docs: dict  # file name -> text, for README and repo instruction files


@dataclass(frozen=True)
class ToolSpec:
    """What the model is told about one tool. Produced by tools, sent by llm_client."""

    name: str
    description: str
    parameters: dict  # JSON schema for the tool's arguments


@dataclass(frozen=True)
class ToolResult:
    """Outcome of one tool call. Produced by tools, sent back to the model and logged."""

    ok: bool
    output: str  # what the model sees (already truncated)
    truncated: bool = False
    command_result: CommandResult | None = None  # full evidence, set only by run_command


@dataclass(frozen=True)
class ToolCall:
    """One tool call the model asked for. Produced by llm_client, executed by tools."""

    id: str
    name: str
    arguments: dict


@dataclass(frozen=True)
class Message:
    """One conversation entry in a provider-neutral shape. agent_loop keeps the list; llm_client translates it.

    role "user":      text from us
    role "assistant": the model's reply (text and/or tool_calls)
    role "tool":      the result of one tool call (tool_call_id, tool_name, text, is_error)
    """

    role: str
    text: str = ""
    tool_calls: tuple = ()
    tool_call_id: str = ""
    tool_name: str = ""
    is_error: bool = False
    raw: object = None  # provider's own reply object, sent back unchanged (keeps thinking signatures)


@dataclass(frozen=True)
class ChatResponse:
    """One model reply. Produced by llm_client."""

    text: str
    tool_calls: tuple  # of ToolCall
    stop_reason: str  # "end_turn", "tool_use", "max_tokens", "refusal" or "other"
    input_tokens: int
    output_tokens: int
    raw: object = None  # provider's own reply object, for Message.raw
