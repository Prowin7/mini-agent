# Architecture

Principle: **the model proposes, the code decides.** The model chooses which tools to call; code
checks every path and command, runs the tests itself, and builds the report from git and captured
output, never from what the model says it did.

## Run, step by step

```
cli ─► config (.env) ─► workspace: clean-tree check ─► create model client
    ─► workspace: new branch agent/<slug> ─► repo_inspector: files, docs, language, test command
    ─► agent_loop
         PLAN     read-only tools + submit_plan  (questions asked, or recorded as assumptions)
         settle the test command (detected / model picks from list / model suggests + user approves)
         BASELINE run tests once before any edit
         EDIT     all tools, until the model replies without tool calls
         VERIFY   run tests, compare with baseline
         REPAIR   any failure left → send output back (max 3 rounds; a round with no edits stops)
    ─► workspace: one commit on the agent branch (or delete the branch if nothing changed)
    ─► reporter: report + patch from git and test results
```

Stops on: all tests pass, repairs used up, 30 tool calls used, model refusal, or model error
(120s request timeout; 503/429 retried twice).

## Tools given to the model

| Tool | Phase | Notes |
|---|---|---|
| `list_files` | plan, edit | `git ls-files`, so gitignored files are skipped |
| `search` | plan, edit | Python regex over repo files; max 200 matches; skips binary and >1MB files |
| `read_file` | plan, edit | Lines shown as `N \| text`, optional line range |
| `edit_file` | edit | Exact replace; `old_text` must match once; keeps CRLF line endings |
| `write_file` | edit | New files only |
| `run_command` | edit | Only allowlisted commands, exact match |
| `submit_plan` | plan | Ends planning: summary, steps, files, test command, assumptions, questions |

Tool errors (bad path, no match, command not allowed) go back to the model as results; they never
crash the run. Output to the model is cut to 10k characters (head + tail); logs keep everything.

## Safety boundaries

- **Inside the repo only:** every path is resolved (symlinks followed) and must stay under the repo
  root; `.git/` and `.env*` are blocked.
- **Commands:** fixed allowlist (`pytest`, `python -m pytest`, `python3 -m pytest`, `npm test`),
  exact match, no shell, 120s timeout that kills the whole process group, API keys removed from
  the command's environment. Other commands run only after the user approves them in the terminal.
- **User work:** refuses to start on uncommitted or untracked changes; never stashes; works on its
  own branch; commits only there.
- **Secrets:** the key comes from the environment only; logs, report and patch are redacted.
- **Bounded:** 30 tool calls, 3 repair attempts, timeouts on commands and model requests.

## Old vs new test failures

The test command runs once before any edit. Failing test ids are read from pytest's
"short test summary info" (`FAILED` / `ERROR` lines). After each edit the two sets are compared:
new failures, old failures still failing, and fixed tests. If names cannot be read (other tools,
crashes), only exit codes are compared and any failure counts as new. Only a full pass is `done`.
An old failure that still fails is sent for repair too, but the model is told to fix it only if it
relates to the task, and otherwise to make no edits and say why. A round without edits ends repairs.

## Model and framework choice

- **Hand-written loop, no framework:** `agent_loop.py` is about 500 lines, every step is visible and
  testable, and the safety checks sit in plain code rather than framework callbacks.
- **Gemini through the official SDK** behind `llm_client.create_client()`. The loop sees only
  neutral types (`Message`, `ToolCall`, `ChatResponse`), so adding Anthropic or OpenAI means one
  new client class. Gemini replies are replayed unchanged because Gemini requires its thought
  signatures to be sent back.
- **Separate read-only plan phase:** the model must look before it edits, and the plan is logged
  before any file changes.

## Modules

| Module | Job |
|---|---|
| `cli.py` | Arguments, exit codes, prints the report |
| `config.py` | Settings and budgets from the environment |
| `workspace.py` | Path checks, clean-tree check, branch, commit, diff |
| `repo_inspector.py` | File list, README/instruction files, language, test command |
| `tools.py` | The tools above; never raises |
| `command_runner.py` | Allowlisted command execution |
| `llm_client.py` | Provider-neutral client, Gemini implementation, timeout and retries |
| `agent_loop.py` | Setup and the phases above |
| `verifier.py` | Baseline, failure parsing, comparison |
| `reporter.py` | Evidence-only report with an "Unresolved issues" section |
| `run_log.py` | Redacted JSONL events and a readable log |

Full design record with every decision and the options considered: `notes/architecture.md`.
