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


@dataclass(frozen=True)
class TestOutcome:
    """One run of the test command, read by verifier."""

    __test__ = False  # not a pytest test class, despite the name

    command_result: CommandResult
    passed: bool  # exit code 0, not timed out, started fine
    failures: tuple  # failing test ids, e.g. "test_calc.py::test_average"
    names_known: bool  # True when failing test names could be read from the output


@dataclass(frozen=True)
class Comparison:
    """Baseline vs after-edit tests. Produced by verifier."""

    status: str  # "pass", "no_new_failures" or "new_failures"
    new_failures: tuple  # failing now, not before
    still_failing: tuple  # failing before and now
    fixed: tuple  # failing before, passing now
    names_known: bool  # False means only exit codes could be compared


@dataclass(frozen=True)
class RunResult:
    """What one agent run did. Produced by agent_loop, used by verifier and reporter.

    Facts (test_runs, tool_calls_used, commit) come from real execution.
    model_summary is only the model's own claim and must not be reported as fact.
    """

    status: str  # "done", "tests_failing", "old_failures_remain", "unverified", "budget_exhausted", "refused" or "error"
    plan: dict  # summary, steps, files_to_change, test_command, assumptions, questions
    test_command: str | None
    test_command_note: str  # how the test command was chosen, or why none ran
    test_runs: tuple  # of CommandResult after edits, in order (the baseline is separate)
    repair_attempts: int
    tool_calls_used: int
    questions_and_answers: tuple  # of (question, answer); answer "" means not answered
    model_summary: str
    error: str = ""
    branch: str = ""
    commit: str | None = None
    jsonl_log: str = ""
    text_log: str = ""
    baseline: TestOutcome | None = None  # tests before any edit
    comparison: Comparison | None = None  # last after-edit run vs baseline
    task: str = ""
    start_branch: str = ""
    start_commit: str = ""
    branch_deleted: bool = False  # the run changed nothing, so the empty agent branch was removed
    report: str = ""  # final summary text, built by reporter from evidence
    report_path: str = ""
    patch_path: str = ""


@dataclass(frozen=True)
class Skill:
    """A short how-to note the model can load. Produced by skills, served by tools."""

    name: str
    description: str  # one line, shown in the skill list
    body: str
