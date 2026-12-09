"""Runs allowlisted commands inside the repo and captures their full output.

No shell is used. Only commands that exactly match the allowlist may run.
API keys are removed from the environment the command sees.
"""

import os
import shlex
import signal
import subprocess
import time
from dataclasses import dataclass

from mini_agent.config import PROVIDER_KEY_VARS

# Gemini's key var is still undecided, so strip both names it may use.
EXTRA_SECRET_VARS = ["GEMINI_API_KEY", "GOOGLE_API_KEY"]


class CommandNotAllowed(Exception):
    """Raised when a command is not on the allowlist or cannot be parsed."""


@dataclass(frozen=True)
class CommandResult:
    command: str
    exit_code: int | None  # None when the command never ran or was killed
    stdout: str
    stderr: str
    duration_seconds: float
    timed_out: bool
    error: str = ""  # set when the command could not start (e.g. not installed)


def parse_command(command):
    try:
        args = shlex.split(command)
    except ValueError as error:
        raise CommandNotAllowed(f"Could not parse command {command!r}: {error}")
    if not args:
        raise CommandNotAllowed("Command must not be empty.")
    return args


def is_secret_var(name):
    if name in PROVIDER_KEY_VARS.values():
        return True
    if name in EXTRA_SECRET_VARS:
        return True
    return name.endswith("_API_KEY")


def build_safe_env():
    safe_env = {}
    for name, value in os.environ.items():
        if not is_secret_var(name):
            safe_env[name] = value
    return safe_env


def to_text(output):
    """Partial output from a killed process may arrive as bytes, str or None."""
    if output is None:
        return ""
    if isinstance(output, bytes):
        return output.decode("utf-8", errors="replace")
    return output


class CommandRunner:
    def __init__(self, repo_root, allowed_commands, timeout_seconds):
        self.repo_root = repo_root
        self.timeout_seconds = timeout_seconds
        self.allowed_commands = []
        for command in allowed_commands:
            self.allowed_commands.append(parse_command(command))

    def is_allowed(self, command):
        return parse_command(command) in self.allowed_commands

    def run(self, command):
        """Run one allowlisted command. Raises CommandNotAllowed; otherwise always returns a result."""
        args = parse_command(command)
        if args not in self.allowed_commands:
            raise CommandNotAllowed(f"Command is not on the allowlist: {command}")

        start_time = time.monotonic()
        try:
            # New session = own process group, so a timeout kills the command and its children.
            process = subprocess.Popen(
                args,
                cwd=self.repo_root,
                env=build_safe_env(),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                start_new_session=True,
            )
        except (FileNotFoundError, PermissionError) as error:
            return CommandResult(
                command=command,
                exit_code=None,
                stdout="",
                stderr="",
                duration_seconds=time.monotonic() - start_time,
                timed_out=False,
                error=f"Could not start command: {error}",
            )

        try:
            stdout, stderr = process.communicate(timeout=self.timeout_seconds)
            timed_out = False
            exit_code = process.returncode
        except subprocess.TimeoutExpired:
            os.killpg(process.pid, signal.SIGKILL)
            stdout, stderr = process.communicate()
            timed_out = True
            exit_code = None

        return CommandResult(
            command=command,
            exit_code=exit_code,
            stdout=to_text(stdout),
            stderr=to_text(stderr),
            duration_seconds=time.monotonic() - start_time,
            timed_out=timed_out,
        )
