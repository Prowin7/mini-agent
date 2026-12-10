# Architecture

Principle: **the model proposes, the code decides.** The model chooses which tools to call; code
checks every path and command, runs the tests itself, and builds the report from git and captured
output, never from what the model says it did.

## Run, step by step

```
cli ─► config (.env) ─► workspace: clean-tree check ─► create model client
    ─► workspace: new branch agent/<slug> ─► repo_inspector: files, docs, language, test command
    ─► skills: read the agent's own skill folder ─► memory: read this repo's saved notes
    ─► agent_loop   (before every model call: clear old tool results; summarize if too big)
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
| `load_skill` | plan, edit | Returns one skill's how-to text; offered only when skills exist |
| `save_note` | edit | Saves one short note about the repo for later runs; max 3 per run |
| `ask_helper` | plan, edit | Hands a question to a read-only helper; returns a short answer; max 2 per run |

Tool errors (bad path, no match, command not allowed) go back to the model as results; they never
crash the run. Output to the model is cut to 10k characters (head + tail); logs keep everything.

## Keeping the history small

Two steps in `context.py` and `agent_loop.py`, both before each model call:

1. **Clear old tool results.** On a copy of the history, tool results older than the last 6
   (`keep_recent_tool_results`) and longer than 200 characters become a one-line placeholder that
   tells the model to call the tool again. `submit_plan` (carries the edit instructions) and
   `load_skill` results are never cleared. The loop's own history stays full. The log gets one line
   each time the number of cleared results goes up.
2. **Summarize when still too big.** If the last reply used more than 50k input tokens
   (`summarize_at_input_tokens`; a characters/4 estimate when the provider gives no count), the model
   writes a short summary with no tools, and the whole history is replaced by one message: task, repo
   context, skill list, the model's summary (labelled "not checked"), facts the agent tracked itself
   (plan, answers, edited files, loaded skills, baseline and last test comparison, repair attempt),
   and the next step for the current phase. At most 3 summaries per run (`max_summaries`). The
   history is replaced whole, never cut partway, so a tool call is never split from its result.
   A failed summary call ends the run as `error`. The log keeps every reply and the summary message.

## Skills

Short how-to notes in `mini_agent/knowledge/skills/<name>/SKILL.md`, each with a `name` (same as the folder)
and a one-line `description` in a `---` header. The first message lists every skill's name and
description; the model opens one with `load_skill` when it fits. Bad skill files are skipped and
logged at setup. Skills come only from the agent's own folder, never the target repo, so repo text
cannot become instructions. Starter skills: `fix-failing-pytest`, `minimal-diff`.

## Repo memory

The agent can save short notes about a repo while it edits (`save_note`, edit and repair phases
only), and the next run on the same repo shows them in its first message. Notes live in the agent's
own `memory/` folder (gitignored), one file per repo named `<folder>-<hash of the full path>.md`,
never inside the repo. Each note is one dated line of at most 200 characters, written to disk right
away; at most 3 per run (`max_notes_per_run`), and the file keeps the newest 10 (`notes_kept`), all
of which are shown. Notes that redaction would change (secrets) are refused. Because the model writes
notes from what it read, they could carry injected text into later runs, so they are shown labelled
"may be outdated and were not checked; the code wins". They are also repeated in a summary message.

## Helper agent

When a question needs many file reads, the main agent can call `ask_helper(question)`
(`helper_agent.py`). The helper starts a fresh conversation with the question and the repo context,
using the same model, and gets only `list_files`, `search` and `read_file`: it cannot edit, run
commands, save notes, load skills or ask another helper. It has its own budget of 8 tool calls per
question (`helper_max_tool_calls`); when they run out it gets one last turn to answer. Its answer is
cut to 1,500 characters and labelled "not checked", so its reads never enter the main history.
Each question costs one call from the main 30-call budget, and a run may ask at most 2
(`helper_max_questions`). A failed helper (model error, no answer, calls used up) comes back to the
main agent as a tool error; the run goes on. `ask_helper` stays in the tool list after the limit is
reached (it then returns an error), because Gemini needs every tool in the history to stay declared.

## Safety boundaries

- **Inside the repo only:** every path is resolved (symlinks followed) and must stay under the repo
  root; `.git/` and `.env*` are blocked.
- **Commands:** fixed allowlist (`pytest`, `python -m pytest`, `python3 -m pytest`, `npm test`),
  exact match, no shell, 120s timeout that kills the whole process group, API keys removed from
  the command's environment. Other commands run only after the user approves them in the terminal.
- **User work:** refuses to start on uncommitted or untracked changes; never stashes; works on its
  own branch; commits only there.
- **Secrets:** the key comes from the environment only; logs, report and patch are redacted.
- **Bounded:** 30 tool calls (a helper question counts as one), at most 2 helper questions of
  8 read-only calls each, 3 repair attempts, 3 history summaries, timeouts on commands and model
  requests.
- **Instructions:** skills are read only from the agent's own folder. Repo notes are model-written,
  capped and labelled as unchecked; secret-looking notes are refused.

## Old vs new test failures

The test command runs once before any edit. Failing test ids are read from pytest's
"short test summary info" (`FAILED` / `ERROR` lines). After each edit the two sets are compared:
new failures, old failures still failing, and fixed tests. If names cannot be read (other tools,
crashes), only exit codes are compared and any failure counts as new. Only a full pass is `done`.
An old failure that still fails is sent for repair too, but the model is told to fix it only if it
relates to the task, and otherwise to make no edits and say why. A round without edits ends repairs.

## Model and framework choice

- **Hand-written loop, no framework:** `agent_loop.py` is about 650 lines, every step is visible and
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
| `agent_loop.py` | Setup, the phases above, summarizing a history that got too big |
| `context.py` | Clearing old tool results, summary request, token estimate |
| `skills.py` | Reads and checks skill folders, formats the skill list |
| `memory.py` | Per-repo notes file: path, saving with limits, formatting for the model |
| `helper_agent.py` | Read-only helper conversation behind `ask_helper` |
| `verifier.py` | Baseline, failure parsing, comparison |
| `reporter.py` | Evidence-only report with an "Unresolved issues" section |
| `run_log.py` | Redacted JSONL events and a readable log |

Full design record with every decision and the options considered: `notes/architecture.md`.
