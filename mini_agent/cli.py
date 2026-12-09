"""Command-line entry point: parses arguments, validates input, loads config."""

import argparse
import os
import sys
from pathlib import Path

from mini_agent.config import ConfigError, load_config, load_env_file

EXIT_OK = 0
EXIT_CONFIG_ERROR = 1
EXIT_USAGE_ERROR = 2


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

    if args.non_interactive:
        mode = "non-interactive"
    else:
        mode = "interactive"

    print(f"repo:     {repo_path}")
    print(f"task:     {task}")
    print(f"provider: {config.provider}")
    print(f"model:    {config.model}")
    print(f"mode:     {mode}")
    print("(agent loop not built yet)")
    return EXIT_OK
