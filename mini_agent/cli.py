"""Command-line entry point: parses arguments, validates input, loads config, starts the run."""

import argparse
import os
import sys
from pathlib import Path

from mini_agent.agent_loop import DONE, run_agent
from mini_agent.config import ConfigError, load_config, load_env_file
from mini_agent.llm_client import LLMError
from mini_agent.workspace import WorkspaceError

EXIT_OK = 0
EXIT_CONFIG_ERROR = 1
EXIT_USAGE_ERROR = 2
EXIT_NOT_DONE = 3  # refused to start, or finished with new test failures or unverified


def build_parser():
    parser = argparse.ArgumentParser(
        prog="python -m mini_agent",
        description="Mini coding agent: inspect a git repo, apply a focused change, run checks.",
    )
    parser.add_argument("repo_path", help="Path to the root of the target git repository.")
    parser.add_argument("task", help="The change to make, in natural language (quote it).")
    parser.add_argument(
        "--non-interactive",
        action="store_true",
        help="Never ask questions; state assumptions in the plan and continue.",
    )
    return parser


def validate_repo_path(raw_path):
    """Return the resolved repo path, or raise ValueError explaining what is wrong."""
    repo_path = Path(raw_path).expanduser().resolve()
    if not repo_path.exists():
        raise ValueError(f"Repository path does not exist: {repo_path}")
    if not repo_path.is_dir():
        raise ValueError(f"Repository path is not a directory: {repo_path}")
    if not (repo_path / ".git").exists():
        raise ValueError(f"Not the root of a git repository (no .git found): {repo_path}")
    return repo_path


def validate_task(raw_task):
    task = raw_task.strip()
    if not task:
        raise ValueError("Task must not be empty.")
    return task


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)

    try:
        repo_path = validate_repo_path(args.repo_path)
        task = validate_task(args.task)
    except ValueError as error:
        print(f"error: {error}", file=sys.stderr)
        return EXIT_USAGE_ERROR

    load_env_file()
    try:
        config = load_config(os.environ)
    except ConfigError as error:
        print(f"config error: {error}", file=sys.stderr)
        return EXIT_CONFIG_ERROR

    interactive = not args.non_interactive
    try:
        result = run_agent(repo_path, task, config, interactive)
    except (WorkspaceError, LLMError) as error:
        print(f"refused: {error}", file=sys.stderr)
        return EXIT_NOT_DONE

    print_result(result)
    if result.status == DONE:
        return EXIT_OK
    return EXIT_NOT_DONE


def print_result(result):
    print()
    print(f"status:     {result.status}")
    print(f"branch:     {result.branch}")
    print(f"commit:     {result.commit or '(no changes)'}")
    print(f"test:       {result.test_command or '(none)'} - {result.test_command_note}")
    print(f"test runs:  {len(result.test_runs)}, repairs: {result.repair_attempts}, tool calls: {result.tool_calls_used}")
    if result.comparison is not None and result.comparison.still_failing:
        print(f"still failing (failed before the change too): {', '.join(result.comparison.still_failing)}")
    if result.error:
        print(f"error:      {result.error}")
    print(f"log:        {result.text_log}")
