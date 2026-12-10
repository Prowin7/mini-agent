"""Run the agent with low limits so a small repo shows every context feature in the log.

Usage (from the mini-agent folder):
    PYTHONPATH=. .venv/bin/python submission/sample-runs/run_demo.py ../sample-repo "<task>"

Same as `python -m mini_agent <repo> "<task>" --non-interactive`, except:
- keep_recent_tool_results=2       old tool results are cleared early
- summarize_at_input_tokens=5_000  the history is summarized on a small repo
- max_summaries=1                  one summary is enough to show it
"""

import os
import sys
from dataclasses import replace
from pathlib import Path

from mini_agent.agent.agent_loop import run_agent
from mini_agent.config import load_config, load_env_file

DEMO_LIMITS = {
    "keep_recent_tool_results": 2,
    "summarize_at_input_tokens": 5_000,
    "max_summaries": 1,
}


def main():
    if len(sys.argv) != 3:
        print(__doc__)
        return 2
    repo_path = Path(sys.argv[1]).expanduser().resolve()
    task = sys.argv[2]

    load_env_file()
    config = replace(load_config(os.environ), **DEMO_LIMITS)
    result = run_agent(repo_path, task, config, interactive=False)
    print(result.report)
    print(f"status: {result.status}")
    print(f"log: {result.text_log}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
