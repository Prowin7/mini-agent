# mini-agent

A small coding agent. Give it a local git repository and a task in plain English; it inspects the
repo, makes a plan, edits files through tools, runs the tests, repairs a bounded number of times,
and writes a report built only from real evidence (git and captured command output).

The agent loop is hand-written (no agent framework). The model is Google Gemini through the
official `google-genai` SDK, behind a small provider-neutral client.

## Prerequisites

- Python 3.10+ (developed on 3.14)
- git
- A Gemini API key (Google AI Studio)
- The target repository's own test tool (for Python repos: pytest)

## Install

```
git clone <this repo> mini-agent
cd mini-agent
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
pip install google-genai
```

## Configure

Copy `.env.example` to `.env` and fill it in. `.env` is gitignored; the agent reads only its own
`.env`, never one inside the target repository.

```
MINI_AGENT_PROVIDER=gemini
MINI_AGENT_MODEL=<a Gemini model id with function calling>
GEMINI_API_KEY=<your key>
```

Real environment variables override `.env`.

## Run

```
python -m mini_agent <path-to-repo> "<task>" [--non-interactive]
```

Example:

```
python -m mini_agent ../starter-repo "The divide function fails when the denominator is zero. Handle this case safely and add tests for the expected behaviour."
```

- The repo must be a git repo root with at least one commit and **no uncommitted or untracked
  changes**; otherwise the agent refuses to start. It never stashes.
- It works on a new branch `agent/<task-slug>` and makes one commit there. Your starting branch
  is never touched. If the run changes nothing, the empty branch is deleted.
- Interactive mode asks you in the terminal when the task is unclear, or before running a test
  command that is not on the allowed list. `--non-interactive` never asks: it records the
  assumption and does not run unapproved commands.
- The test command runs inside the target repo, so its tools must be on `PATH` (for a Python repo,
  activate the environment that has pytest).

Exit code: `0` = all tests pass after the change; `1` = config error; `2` = bad arguments;
`3` = refused to start, or finished without passing tests (see the report).

## Output

Everything goes to `logs/` in this folder (never into the target repo), one set per run:

| File | What |
|---|---|
| `<run>.log` | Readable execution log: plan, every tool call and result, test output |
| `<run>.jsonl` | The same events as JSON lines, including full command output |
| `<run>-report.md` | Final report (also printed): files changed, tests run, plan, unresolved issues |
| `<run>.patch` | The exact diff the agent committed |

Secrets (the configured key and key-shaped strings) are redacted before anything is written.

## Context features

Five features keep what the model sees small and useful. Each one shows up in the log.

1. **Clearing old tool results.** Before each model call, tool results older than the last 6 and
   longer than 200 characters are swapped for a one-line placeholder ("call the tool again if you
   need it"). The log says how many were cleared.
2. **Summaries.** If the conversation still grows past 50k input tokens, the model writes a short
   summary and the whole history is replaced by one message: the task, that summary, and facts the
   agent tracked itself (plan, edited files, test results). At most 3 per run.
3. **Skills.** Short how-to notes in `mini_agent/skills/<name>/SKILL.md`. The model sees their names
   and one-line descriptions at the start and opens one with `load_skill` when it fits.
4. **Repo memory.** While editing, the model can save up to 3 one-line notes about the repo with
   `save_note`. The next run on the same repo shows the newest 10, marked as unchecked. Notes live in
   this folder's `memory/` (gitignored), never in the target repo.
5. **Helper agent.** For a question that needs many file reads, the model calls `ask_helper`. A
   read-only helper (list, search, read; 8 calls) answers in a fresh conversation and only its short
   answer comes back, so the reads never fill the main history. At most 2 per run.

All limits are fields in `mini_agent/config.py`. To see every feature on a small repo, use
`submission/sample-runs/run_demo.py`, which runs the agent with low limits.

## Cost

Small. The two sample runs used about 6.9k input / 0.5k output tokens and 5.8k input / 1.7k output
tokens. Budgets cap a run at 30 tool calls and 3 repair attempts, plus at most 2 read-only helper
questions of up to 8 reads each. Gemini's free tier allows only about 20 requests a day, which a
single run can use up.

## Tests

```
python -m pytest -q
```

247 tests, no network: the model is replaced by a scripted fake, and git work happens in temporary
repositories.

## Submission contents

| Path | What |
|---|---|
| `mini_agent/` | Agent source |
| `tests/` | Agent tests |
| `submission/ARCHITECTURE.md` | Short architecture note |
| `submission/LIMITATION.md` | A failure met during real runs, and improvements |
| `submission/sample-runs/` | Real execution logs, the final report of a run, and `run_demo.py` |
| `submission/target-repo.patch` | What the agent changed in the target repo (kept apart from the agent code) |
| `notes/architecture.md` | Full design record with every decision and its options |
| `notes/progress.md` | Step-by-step build log |

## Use of AI tools

Built with Claude Code as a development aid. I made the design decisions (each is recorded with
its options in `notes/architecture.md`), reviewed the code module by module, and asked for
changes where it was wrong (for example, how old test failures are treated). The full working
sessions are in `notes/session-1.md` and `notes/session-2.md`. The agent itself does not wrap
any existing coding-agent product.
