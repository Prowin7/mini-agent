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
