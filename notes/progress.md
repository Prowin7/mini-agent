# Progress

## 2026-12-09
- Read spec (todo.pdf).
- Wrote `notes/architecture.md`: 11 modules, data flow for one run, 12 decisions.
- Decisions made:
  1. Interface: CLI only
  2. Model: provider-agnostic `llm_client`
  3. Loop: hand-written tool-calling loop
  4. Planning: separate read-only plan phase, then edit phase
  5. Edits: `edit_file` for changes, `write_file` only for new files
  6. Commands: allowlist only
  8. Dirty tree: refuse to start on uncommitted/untracked changes; agent never stashes
  9. Ambiguous tasks: ask in terminal; `--non-interactive` → state assumption
  11. Logs: JSONL events + readable text view
- Open (decide when we reach that module):
  - 12. Pre-existing vs new failures → from real failures, when building `verifier`
- No code yet. Next: `config` + `cli`.

### Step 1: config + cli (done)
- Choices: python-dotenv for `.env`; provider-standard key vars; run via `python -m mini_agent`; pytest from the start.
- Added `mini_agent/config.py`, `mini_agent/cli.py`, `__main__.py`, `requirements.txt`, `.env.example`.
- Tests: `tests/test_config.py`, `tests/test_cli.py`, 17 passing (`.venv/bin/python -m pytest -q`).
- CLI currently prints a summary and stops; wired to `agent_loop` later.
- Next: `workspace` (path guard + clean-tree check).

### Decision: llm_client factory
- `create_client(config)` returns a Gemini, Anthropic or OpenAI client; all share `chat()` with neutral types.
- Recorded in `notes/architecture.md` (Section 5, "llm_client design"). No code yet.
- Config will gain a `gemini` provider entry when `llm_client` is built.
- Sub-decisions: official SDKs; install only the SDK in use (lazy import); single `llm_client.py`. Gemini key var still open.

### Step 2: workspace (done)
- Choices: block `.git/`; block `.env*` files; gitignored files don't count as dirty.
- Added `mini_agent/workspace.py` + `tests/test_workspace.py`; 34 tests passing.
- Not wired into `cli` yet (will be when `agent_loop` exists).
- Next: `command_runner`.

### Step 2b: workspace changes
- `require_clean_tree` now uses one `git status --porcelain=v2 --branch` call (same length; one call instead of three).
- New rule: after the clean check, create `agent/<task-slug>` from the current branch, refuse if it exists, never switch back, one commit there at the end (`create_agent_branch`, `commit_all`).
- 43 tests passing.

### Step 3: command_runner (done)
- Decision 7 = C: `--test-cmd` flag, else heuristics, else ask model.
- Decision 10: 30 tool calls, 3 repairs, 120s timeout, 10k chars (added to `config.py`).
- Choices: exact allowlist match; strip API key env vars.
- Added `mini_agent/command_runner.py` + tests; 54 tests passing.
- Next: `tools`.

### Refactor: models.py
- Data objects shared between modules now live in `mini_agent/models.py` (moved `GitSnapshot`, `CommandResult`). `Config` and errors stay in their modules.
- No behaviour change; 54 tests passing.

### Step 4: tools (done)
- Choices: `git ls-files` for listing/search; `read_file` shows line numbers + optional range; truncation keeps head + tail.
- Added `ToolSpec`, `ToolResult` to `models.py`; `Workspace.list_repo_files()`; `mini_agent/tools.py` + tests. 87 tests passing.
- Next: `repo_inspector` (includes Decision 7 C, and whether a model-guessed test command needs user confirmation).

### Change: fixed command list
- Decision 7 revised: fixed `ALLOWED_COMMANDS` in `config.py` (`pytest`, `python -m pytest`, `python3 -m pytest`, `npm test`). Agent runs only these. `--test-cmd` flag dropped.
- `repo_inspector` picks one from the list by heuristics; else the model picks from the list. No user confirmation needed.
- 88 tests passing.

### Step 5: repo_inspector (done)
- Choices: `python -m pytest` first (fallback `python3 -m pytest`, then `pytest`); read README + AGENTS/CLAUDE/CONTRIBUTING; mixed repo → model picks; full file list capped at 10k.
- Added `RepoContext` to `models.py`; `mini_agent/repo_inspector.py` + tests. 103 tests passing.
- Next: `llm_client` (open: Gemini key var).

### Change: confirm suggested commands for other languages
- Python/JS: fixed list only. Other languages: model suggests a test command; user confirms in the terminal; then `CommandRunner.add_confirmed_command()` allows it for this run.
- `RepoContext.command_choice`: `detected` / `pick_from_list` / `suggest_and_confirm`. Prompt + model suggestion get wired in `agent_loop`.
- `--non-interactive`: suggested command is not run; report says unverified.
- 106 tests passing.

### Step 6: llm_client (Gemini only)
- `GEMINI_API_KEY`; `google-genai` installed (only SDK in use; listed as a comment in `requirements.txt`).
- `mini_agent/llm_client.py`: `LLMClient` base, `GeminiClient`, `create_client()` factory (`CLIENT_CLASSES`), `assistant_message()`.
- Added `ToolCall`, `Message`, `ChatResponse` to `models.py`; `Message.raw` replays the provider reply unchanged (Gemini thought signatures).
- Tests use a fake SDK client (no network): 16 new, 122 total passing. Not yet tried against the real Gemini API.
- Next: `run_log`.

### Step 7: run_log (done)
- Choices: redact configured key + key patterns; short on screen, full in files; full command output in JSONL.
- Added `mini_agent/run_log.py` + tests; 133 tests passing.
- Next: `agent_loop` (explore/plan → edit), which also wires the command-confirmation prompt and clarification questions.

### Step 8: agent_loop (done, awaiting review)
- `mini_agent/agent_loop.py`: `run_agent()` (setup → loop → commit) and `AgentLoop` (plan → questions → test command → edit → test → repair ≤3).
- `submit_plan` is a loop-control tool defined in `agent_loop`, offered only while planning; not counted in the 30-call budget.
- `cli` now calls `run_agent`; exit 3 when refused or not `done`. CLI tests use a fake `run_agent`.
- Added `RunResult` to `models.py`. 22 new tests (fake model, real temp git repos); 155 passing.
- Picks made without asking (for review): commit even when tests fail; pass = exit code 0 until `verifier`; text-only plan accepted as the plan.
- Next: `verifier` (Decision 12: old vs new failures).

### Real run 1 (Gemini)
- Demo repo `/tmp/mini-agent-demo` (average divided by len-1, 2 failing tests). Result `done`, 4 tool calls, 0 repairs, ~8.8k tokens in. Fix committed on `agent/fix-the-bug-in-average-so`; master untouched; no key in logs.

### Step 9: verifier (done)
- Decision 12 closed: parse pytest names + exit-code fallback; success = all tests pass.
- Changed after review: a test that failed before and still fails means the fix didn't work, so it gets a repair too. Repairs used up with only old failures → `old_failures_remain` (exit 3); with new ones → `tests_failing`.
- Repair prompt: fix old failures only if related to the task; otherwise make no edits and say why. A repair round with no edits stops repairs (same files would give the same result).
- `mini_agent/verifier.py`; `TestOutcome`, `Comparison` in `models.py`; baseline + compare wired into `agent_loop`; repair prompt names new vs old failures.
- 19 new tests; 174 passing.
- Next: `reporter`.

### Step 10: reporter (done, awaiting review)
- `mini_agent/reporter.py`: report from git + command results + RunResult; model's plan and summary labelled "not verified".
- `run_agent` writes `logs/<run>-report.md` and `logs/<run>.patch` (redacted) after committing; cli prints the report.
- Added `Workspace.changed_files()` / `diff()`, `RunLog.redact()`, report fields on `RunResult`. `describe_comparison` now lists fixed tests on a full pass.
- 7 new tests; 184 passing.
- Added "Unresolved issues" (last section): failing tests from the last run (new vs old, or exit code if names unreadable), changed files with no test run after them, early stops (budget/refused/error), unanswered questions. 190 passing.
- Next: README, sample run, starter-repo patch, limitation note.

### Fixes from real runs (sample-repo)
- First run hung on the first Gemini call (no request timeout). Added `model_timeout_seconds=120` (SDK `HttpOptions.timeout`); timeouts and connection errors become `LLMError` (catches httpx2 or httpx, whichever the SDK uses).
- Second run got Gemini `503 UNAVAILABLE` (high demand). Added retry: 503/429 retried twice, waiting 2s then 5s; each retry is logged.
- Decision 8b changed: a run that changes nothing switches back to the starting branch and deletes the empty agent branch (`-d`; refuses if it has commits or uncommitted changes). Report says so.
- 202 tests passing.

### Step 11: submission docs
- `README.md` (setup, config, run, output, cost, AI use), `submission/ARCHITECTURE.md`, `submission/LIMITATION.md`, `submission/sample-runs/` (2 real runs), `submission/target-repo.patch` (sample-repo, via git diff).
- Fixed: `Workspace.diff()` trimmed git output, corrupting the patch's last blank context line; now unstripped, with a test that `git apply --check` passes (fails on the old code). 203 tests.
- Fixed `.env.example` (was anthropic/openai; now gemini + GEMINI_API_KEY).
- Not covered: the real Live2.ai starter repo was not available; `target-repo.patch` is from `../sample-repo`.

### Step 12: clear old tool results (done)
- `mini_agent/context.py`: before each model call, a copy of the history has tool results older than the last 6 replaced with a short placeholder, if over 200 chars. `self.messages` stays full.
- Never cleared: `load_skill` (no such tool yet; protected ahead of time) and `submit_plan` (its reply carries the edit instructions).
- Wired into `AgentLoop.converse`. 6 new tests in `tests/test_context.py`; 209 passing.
- Follow-up: the "keep last 6" number is now `Config.keep_recent_tool_results` (default 6, Config field only, like the other budgets). Added a full-loop test (`test_old_large_tool_results_are_cleared_in_the_loop`): with keep=1 an old large `read_file` result is cleared in what the model gets, short and recent ones are kept, the old `submit_plan` reply stays, and `loop.messages` keeps the full text. 210 passing.

### Step 13: summarize a history that got too big (done)
- Decisions: trigger on the last reply's `input_tokens` (chars/4 estimate when 0); history replaced whole by one user message (task, repo context, model summary labelled "not checked", agent facts, phase instructions, tool calls left); limits are Config fields `summarize_at_input_tokens=50_000`, `max_summaries=3`.
- Summary call sends the same tools (so the provider accepts the tool calls in history) and asks for none; tool calls in its reply are ignored. Not counted toward the tool budget. A failed summary call ends the run as `error`.
- Facts: plan and steps, user answers, edited files, test command, baseline, last comparison, repair attempt, tool calls used.
- Simplified after review: `context.py` holds only `SUMMARY_REQUEST` and `estimate_tokens`; the loop has `history_too_big`, `summarize_history`, `resume_text` and a one-line next step per phase (`RESUME_INSTRUCTIONS`). Dropped the cap-reached log flag and the separate facts/instructions methods. Full history is gone from `loop.messages` after a summary; the log keeps every reply, tool call and the resume text.
- Not verified against real Gemini: the summary request is a user message right after tool results.
- 5 new tests; 215 passing.

### Step 14: skills (done)
- Decisions: skills live only in the agent's own `mini_agent/skills/<name>/SKILL.md` (never the target repo: prompt-injection risk); header `name` (must match folder) + one-line `description`; start message lists name + description; `load_skill(name)` is read-only, allowed in every phase, counts toward the tool budget; after a summary the skill list is repeated and loaded skill names are listed as facts.
- `mini_agent/skills.py` (`load_skills` returns skills + reasons for skipped ones, logged at setup; `format_skill_list`), `Skill` in `models.py`, `LOAD_SKILL_SPEC` in `tools.py` (offered only when skills exist, so existing tool-list tests are unchanged).
- Starter skills: `fix-failing-pytest`, `minimal-diff`. `load_skill` results were already never cleared (step 12).
- 12 new tests; 227 passing.
- Updated `submission/ARCHITECTURE.md` (history-size and skills sections, tool and module tables) and `notes/architecture.md` (Decisions 13-15, module list).

### Step 15: repo memory (done)
- Decisions: one file per repo at `memory/<folder>-<sha256 of full path, 12 chars>.md` in the agent's folder (gitignored), never in the repo. `save_note(text)` only outside the plan phase (edit + repair), counts toward the tool budget, written to disk right away.
- Limits (Config): `max_notes_per_run=3`, `notes_kept=10` (file keeps the newest 10; all are shown). Notes are one line, max 200 chars, dated; notes that redaction would change (secrets) are refused.
- Shown in the first message and in the summary message, labelled "may be outdated and were not checked; the code wins" (notes come from the model, so they could carry injected text).
- `mini_agent/memory.py` (`RepoMemory`, `memory_path`, `format_notes`); `SAVE_NOTE_SPEC` in `tools.py` (offered only when memory is on); `run_agent(memory_dir=...)` for tests.
- 12 new tests incl. two real runs on one repo; 239 passing.
- Docs: memory section in `submission/ARCHITECTURE.md`, Decision 16 in `notes/architecture.md`.

### Step 16: helper agent (done)
- Decisions: `ask_helper(question)` costs 1 main tool call; the helper gets a fresh conversation, only `list_files`/`search`/`read_file`, its own 8 calls (one last turn to answer when they run out), max 2 questions per run; answer cut to 1,500 chars and labelled not checked; failures are tool errors, the run continues. Config: `helper_max_questions`, `helper_max_tool_calls`, `helper_answer_chars`.
- `mini_agent/helper_agent.py` (`run_helper`, `ASK_HELPER_SPEC`); `AgentLoop.ask_helper`. Helper steps logged under phase `helper`.
- `ask_helper` stays in the tool list after the limit (returns an error): removing a tool mid-run could make Gemini reject history that calls it.
- Changed existing test: plan-phase tool list now includes `ask_helper` (on by default).
- Docs: README budget line, `submission/ARCHITECTURE.md` helper section, Decision 17 in `notes/architecture.md`.
- 8 new tests; 247 passing.

### Step 17: demo runs (in progress)
- Clearing is now logged: one info line when the number of cleared tool results goes up (resets after a summary). Test asserts it logs 1, then 2, not every call.
- `submission/sample-runs/run_demo.py`: runs the agent with low limits (keep 2 results, summarize at 5k tokens, 1 summary) so a small repo shows every feature.
- First real demo run (2026-12-10) stopped by Gemini free-tier daily quota (429, 20 requests/day) after `load_skill` x2 and the start of a helper question. It left `../sample-repo` on an empty branch `agent/fix-subtract-so-it-returns-a`.
- Cleaned up: `../sample-repo` back on `master`, empty branch deleted (it had no commits).
- Finding: a 429 for the *daily* quota is retried like a short rate limit (2s, 5s), which cannot help. Not fixed yet.
- Docs: README "Context features" section (the five features, simply), test count 247, free-tier note; `sample-runs/README.md` demo-script section; ARCHITECTURE notes the clearing log line.
- Next: rerun when quota resets, save runs 3-4 into `submission/sample-runs/`.

### Cleanup: removed llm_client factory
- Deleted `LLMClient` base, `CLIENT_CLASSES`, `create_client()`; `agent_loop` builds `GeminiClient(config)` directly. Gemini is the only client, so the factory was dead weight.
- Removed the 2 factory tests; 245 passing. Agent not run (no API credits).
- Left as is: `MINI_AGENT_PROVIDER` / `PROVIDER_KEY_VARS` in config, and older notes that describe the factory.

### Cleanup: removed provider setting
- `MINI_AGENT_PROVIDER`, `PROVIDER_KEY_VARS` and `Config.provider` removed; config needs only `MINI_AGENT_MODEL` and `GEMINI_API_KEY`.
- `command_runner.is_secret_var` drops the redundant provider-key check (`*_API_KEY` suffix already covers it).
- Tests: removed 4 provider tests in `test_config.py`, switched config/cli tests to `GEMINI_API_KEY`, dropped `provider=` from `Config(...)` in tests. 241 passing.
- Docs: `.env.example`, README, `requirements.txt`, LIMITATION.md updated.

### Cleanup: grouped mini_agent into folders
- `agent/` (agent_loop, helper_agent, context, llm_client), `repo/` (workspace, repo_inspector, command_runner, tools, verifier), `knowledge/` (memory, skills + skills/ folder), `output/` (run_log, reporter). `cli`, `config`, `models`, `__main__` stay at the top.
- Moved with `git mv`; only import lines changed. Skill folder path in README/ARCHITECTURE updated. 241 passing.
