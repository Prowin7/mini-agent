# Mini Coding Agent: Architecture (draft)

Source spec: `todo.pdf` (Live2.ai take-home). Language: Python.
Status: design only. Decisions recorded 2026-12-09 (see Section 5).

## Decision summary

| # | Topic | Choice |
|---|---|---|
| 1 | Interface | **A**: CLI only |
| 2 | Model | **D**: provider-agnostic `llm_client`; a factory returns a Gemini, Anthropic or OpenAI client, all with the same `chat()` (Section 5, "llm_client design") |
| 3 | Loop | **A**: hand-written tool-calling loop |
| 4 | Planning | **A**: separate read-only plan phase, then edit phase |
| 5 | Edits | **A + B**: `edit_file` for changes, `write_file` only for new files |
| 6 | Commands | **A**: allowlist only (the fixed list in `config.py`, exact match) |
| 7 | Test command detection | Fixed allowed list in `config.py`: `pytest`, `python -m pytest`, `python3 -m pytest`, `npm test`. Heuristics pick one from the list; Python/JS repo but unclear → the model picks from the list; other languages → the model suggests any command and the user must confirm it in the terminal before it is added for this run. No `--test-cmd` flag. |
| 8 | Dirty tree | **A**: refuse to start if any uncommitted or untracked changes; agent never stashes |
| 8b | Agent branch | After the clean check, create `agent/<task-slug>` (first 6 words) from the current branch; refuse if it exists; never switch back; one commit on that branch at the end |
| 9 | Ambiguous tasks | **C**: ask in terminal; `--non-interactive` → state assumption and continue |
| 10 | Budgets | 30 tool calls, 3 repair attempts, 120s command timeout, 10,000 chars of output to the model (in `config.py`) |
| 11 | Logs | **B**: JSONL events + readable text view |
| 12 | Pre-existing vs new failures | Baseline run before edits; compare pytest `FAILED`/`ERROR` names from the short summary; no readable names → exit code only (any failure counts as new). Success = all tests pass (`done`). Any remaining failure, old or new, gets a repair; the prompt says fix old failures only if related to the task, else make no edits and say why. A repair round with no edits ends repairs. Repairs used up: only old failures left → `old_failures_remain`, else `tests_failing` (both exit 3). |
| 13 | Clearing old tool results | On a copy before each model call: results older than the last 6 (`Config.keep_recent_tool_results`) and over 200 chars become a placeholder; `submit_plan` and `load_skill` never cleared |
| 14 | Summarizing a too-big history | **A/A/A**: trigger on last reply's `input_tokens` > 50k (chars/4 estimate if 0); model summary + agent-tracked facts; whole history replaced by one user message; max 3 per run (Config fields only) |
| 15 | Skills | **A/A/yes/A**: agent's own `mini_agent/skills/<name>/SKILL.md` only (header `name` + `description`); start message lists name + description; read-only `load_skill` in every phase, counted in the budget; after a summary, loaded skill names listed as facts |
| 16 | Repo memory | **A**: `memory/<folder>-<path hash>.md` in the agent's folder (gitignored); `save_note` in edit/repair only, counted in the budget, saved at once; max 3 notes per run, newest 10 kept and shown; one line, 200 chars, secrets refused; shown labelled as unchecked |
| 17 | Helper agent | `ask_helper(question)`: fresh read-only conversation (list_files, search, read_file); costs 1 main call, own 8 calls inside; max 2 per run; answer cut to 1,500 chars, labelled unchecked; failures return as tool errors |

---

## 1. What the agent does in one sentence

Given `repo_path` and a `task`, it inspects the repo, writes a plan, edits files
through a small set of tools, runs tests, repairs a bounded number of times, then
prints a summary that is backed by real command output.

---

## 2. Modules

```
mini_agent/
  cli.py            entry point
  config.py         settings and limits
  workspace.py      safety boundary (paths + git state)
  repo_inspector.py first look at the repo
  tools.py          tool schemas and implementations
  command_runner.py runs subprocesses safely
  llm_client.py     talks to the model API
  models.py         data objects shared between modules (no logic)
  agent_loop.py     orchestrates the phases
  context.py        keeps the history sent to the model small
  skills.py         reads skill folders (skills/<name>/SKILL.md)
  memory.py         per-repo notes saved between runs (memory/, outside the repo)
  helper_agent.py   read-only helper that answers one question (ask_helper)
  verifier.py       baseline vs after-change test comparison
  run_log.py        readable execution log
  reporter.py       final summary
```

| Module | Role | Owns | Does NOT do |
|---|---|---|---|
| `cli.py` | Run as `python -m mini_agent <repo_path> "<task>" [--non-interactive]`. Validates the path is an existing git repo root and the task is non-empty. Exit codes: 0 ok, 1 config error, 2 usage error. No `--test-cmd` flag (Decision 7). | Argument validation | Any agent logic |
| `config.py` | Reads `MINI_AGENT_PROVIDER`, `MINI_AGENT_MODEL` and the provider's standard key var (`ANTHROPIC_API_KEY` / `OPENAI_API_KEY`). Loads only the agent's own `.env` (python-dotenv); real env vars win. Budgets added later (Decision 10). | One `Config` object | Never prints the key (excluded from repr) |
| `workspace.py` | The safety boundary. Resolves every path against the repo root and rejects anything outside (incl. `..` and symlink escapes). Checks `git status` at start and **refuses to run** if anything is modified or untracked, telling the user to commit or stash. | `resolve_path()`, `require_clean_tree()`. Also blocks `.git/` and `.env*` files; gitignored files don't count as dirty; repo must be the git root and have at least one commit. | File I/O itself; never stashes |
| `repo_inspector.py` | Builds a `RepoContext`: files (via `git ls-files`), README* + AGENTS.md/CLAUDE.md/CONTRIBUTING.md at root, language (python/javascript/mixed/unknown) and a test command from the allowed list: npm test if package.json has a real test script; for Python `python -m pytest`, else `python3 -m pytest`, else `pytest` (first whose program is on PATH). Mixed or unclear → None, model picks later. `format_repo_context()` gives the model's first view (file list capped at 10k). | `inspect_repo()` | Deciding what to change |
| `tools.py` | Six tools: `list_files`, `search` (Python regex), `read_file` (`N | text` lines, optional range), `edit_file` (exact unique-match replace; keeps CRLF), `write_file` (new files only), `run_command` (allowlisted). Files come from `git ls-files` (gitignored and `.env*` skipped). Plan phase gets only the 3 read tools. Bad input or failures return `ToolResult(ok=False)` instead of raising. Output over 10k chars keeps head + tail. | `Tools.specs()`, `Tools.execute()` | Looping, retries |
| `command_runner.py` | Runs one command: no shell, cwd = repo, own process group (timeout kills children too), captures exit code + stdout + stderr. Command must exactly match the allowlist (no extra args). Strips API key env vars. Keeps full output; the 10k cap is applied in `tools` when output goes to the model, so `verifier` still sees everything. | `run(cmd) -> CommandResult` | Interpreting test results |
| `llm_client.py` | `create_client(config)` factory returns `GeminiClient`, `AnthropicClient` or `OpenAIClient`. All share one `chat()` method that takes and returns neutral types, so `agent_loop` never sees provider formats. Counts tokens for cost reporting. | Factory + 3 clients + neutral types | Business logic, retries of tool calls |
| `agent_loop.py` | `run_agent()` does setup (clean check, client, branch, inspect), runs `AgentLoop`, then one commit on the agent branch. `AgentLoop.run()`: PLAN (read-only tools + `submit_plan`) → questions (asked, or recorded as unanswered in `--non-interactive`) → test command (detected / model picks from list / model suggests + user approves) → EDIT until the model stops calling tools → run tests → REPAIR up to 3 times. Stops on budget (30 tool calls, `submit_plan` not counted), refusal or model error; tests still run after a budget stop if edits started. Pass = exit code 0 (verifier will refine). | `run_agent()`, `AgentLoop`, `RunResult` | Tool internals, judging old vs new failures |
| `verifier.py` | `Verifier.run()` runs + logs the test command, returns `TestOutcome` (passed, failing ids, names_known). `parse_failures()` reads pytest's short summary. `compare(baseline, after)` → `Comparison` (pass / no_new_failures / new_failures, plus new, still failing, fixed). Baseline runs after the test command is settled (end of PLAN), before any edit. | `Verifier`, `compare()` | Fixing code |
| `run_log.py` | `RunLog.event()` writes one redacted JSON line to `logs/<timestamp>.jsonl` (the record of the run) and a readable line to `logs/<timestamp>.log` and the screen. Helpers: `info()`, `model_reply()`, `tool_call()`. Redacts the configured API key and key-like patterns (AIza…, sk-…, ghp_…). Screen shows up to 10 lines per event; files keep everything, including full command output past the 10k model cut. Same-second runs get `-2`, `-3` names. | The event list | Formatting the final summary |
| `reporter.py` | `build_report()` makes Markdown from evidence only: files changed from `git diff --name-status <start> HEAD`, tests from real `CommandResult`s (baseline, each after-edit run, comparison), status/budgets from `RunResult`. The model's plan and summary appear only in labelled sections ("not verified"). Last section "Unresolved issues": failing tests, untested changes, early stops, unanswered questions. `run_agent` saves `logs/<run>-report.md` and `logs/<run>.patch`, both redacted, after the commit. | `build_report()` | Running anything new |

Key design principle: the model proposes, the code verifies. Success, files
changed and test results in the report come from captured data, never from
model text alone. This maps directly to the spec's "report success only when
supported by actual output".

---

## 3. Data flow during one run

```
cli ──► config ──► workspace.require_clean_tree()
                        │  dirty or untracked? → exit: "commit or stash first"
                        ▼
              workspace.create_agent_branch(task) ── git switch -c agent/<slug>
                        │  (exists? → exit)
                        ▼
              repo_inspector.inspect() ──► RepoContext
                        │
                        ▼
              verifier.baseline()  ── runs test cmd once, stores BaselineResult
                        │
                        ▼
 ┌──────────── agent_loop ────────────────────────────────────────┐
 │ Phase 1 EXPLORE+PLAN                                            │
 │   model gets: task + RepoContext + baseline summary             │
 │   tools allowed: list_files, search, read_file (read-only)      │
 │   output: Plan {files_to_change, steps, assumptions, questions} │
 │   questions? interactive → ask in terminal, add answer to plan  │
 │              --non-interactive → log as assumption, continue    │
 │                                                                 │
 │ Phase 2 EDIT                                                    │
 │   tools allowed: read + edit/write                              │
 │   every write → workspace check (inside repo, not protected)    │
 │                                                                 │
 │ Phase 3 VERIFY                                                  │
 │   verifier.compare(baseline, run_tests())                       │
 │     new failures? ──yes──► Phase 4 REPAIR (attempt n ≤ MAX) ─┐  │
 │           │no                                                │  │
 │           ▼                                          back to VERIFY
 │        done                                                     │
 └─────────────────────────────────────────────────────────────────┘
                        │
                        ▼
              reporter.build_report(log, git diff, verifier results)
                        │
                        ▼
              workspace.commit_all(message) ── one commit on agent/<slug> only
                        │
                        ▼
              print summary + save log + save diff/patch
```

Every arrow inside the loop also writes an event to `run_log`.

Stop conditions (any one ends the loop):
- tests show no new failures → success
- repair attempts reach the limit → stop, report as unresolved
- total tool calls reach the limit → stop, report as incomplete
- model says it cannot proceed / needs info → stop, report question
- unrecoverable error (API down, repo not a git repo) → stop with clear message

---

## 4. Main data objects

All of these live in `mini_agent/models.py` (decided 2026-12-09). Settings (`Config`) and errors stay in their own modules.

| Object | Fields (approx.) | Produced by → used by |
|---|---|---|
| `RepoContext` | root, tree, language, test_command, readme_text, instruction_files | inspector → loop, verifier |
| `GitSnapshot` | branch, head_commit (tree is clean by rule) | workspace → reporter (diff base) |
| `ToolResult` | ok, output, error, truncated | tools → loop, log |
| `CommandResult` | cmd, exit_code, stdout, stderr, duration, timed_out | runner → verifier, log |
| `TestOutcome` | command_result, passed, failures, names_known | verifier → loop, reporter |
| `Comparison` | status, new_failures, still_failing, fixed, names_known | verifier → loop, reporter |
| `Plan` | summary, files, steps, assumptions, open_questions | model (phase 1) → log, reporter |
| `RunResult` | status, plan, test_command (+ note), test_runs, repair_attempts, tool_calls_used, questions_and_answers, model_summary (claim only), error, branch, commit, log paths | agent_loop → cli, reporter |
| `RunReport` | files_changed, diff, commands_run, final_status, assumptions, limitations | reporter → console / file |

---

## 5. Decisions (options + tradeoffs, kept for the review)

Chosen options are in the summary table at the top. Open: 12.

### Decision 1: Interface: CLI only, FastAPI, or Flask?

Facts from the spec: "A command-line interface is sufficient. A graphical
interface is optional and will not earn additional credit by itself." Hosted
service is listed as out of scope.

| Option | Pros | Cons |
|---|---|---|
| **A. CLI only (argparse)** | Zero extra deps; matches spec; easiest to demo and to change live in the review; log prints straight to terminal | No UI to show off |
| **B. CLI + FastAPI wrapper later** | Async-friendly, auto OpenAPI docs; could stream the log | Adds a server, request lifecycle, concurrency and auth questions; an HTTP endpoint that runs commands on your machine is a new safety surface; no grading credit |
| **C. CLI + Flask wrapper later** | Simpler than FastAPI for a single page | Same cons as B; sync model makes streaming the log clumsier |

Assessment (facts, not a pick): none of the 6 grading areas reward a web layer,
and it adds attack surface to a tool that runs shell commands. If you want one,
the module layout above lets you add it later as a thin layer over
`agent_loop.run()` without touching anything else.

### Decision 2: Model provider

| Option | Pros | Cons |
|---|---|---|
| **A. Anthropic Claude (API)** | Strong at code edits and tool use; native tool calling | Paid; need key |
| **B. OpenAI (API)** | Also strong tool calling; widely known | Paid; need key |
| **C. Local model via Ollama** | Free, private | Weaker tool calling; slower; less reliable edits → hurts the 20% "code changes" score |
| **D. Provider-agnostic via `llm_client`** | Swap by config | Slightly more code to normalise message formats |

Expected cost per run with a hosted model is small (tens of thousands of tokens),
but should be measured and written in the README as the spec asks.

#### llm_client design (chosen)

```
config.provider ──► create_client(config) ──► GeminiClient
                                          ├─► AnthropicClient
                                          └─► OpenAIClient
                    all implement: chat(system, messages, tools) -> ChatResponse
```

Neutral types (the only things `agent_loop` sees):

| Type | Fields |
|---|---|
| `ToolSpec` | name, description, parameters (JSON schema) |
| `Message` | role (`user` / `assistant` / `tool`), text, tool_calls, tool_call_id |
| `ToolCall` | id, name, arguments (dict) |
| `ChatResponse` | text, tool_calls, stop_reason, input_tokens, output_tokens |

Each client translates neutral → provider request, and provider response →
neutral. Unknown provider → `ConfigError` (config already validates this).
Gemini doesn't always return tool-call ids, so `GeminiClient` generates its own.

Tradeoff: three translators to maintain and test, in exchange for switching
provider with one env var. Adding a provider = one new class + one factory line.

Sub-decisions:
- **Chosen:** official SDKs (`anthropic`, `openai`, `google-genai`).
- **Chosen:** lazy import: only the chosen provider's SDK is installed; clear error if it's missing.
- **Chosen:** one `llm_client.py` file.
- **Chosen:** Gemini key var `GEMINI_API_KEY` (`GOOGLE_API_KEY` is also stripped from command env, since the SDK reads it).
- **Built so far:** `GeminiClient` only; `CLIENT_CLASSES` in the factory returns a clear error for anthropic/openai until they're added.
- Assistant `Message`s keep the provider's raw reply (`raw`) and send it back unchanged: Gemini requires its thought signatures on later turns, and current Claude models require their thinking blocks the same way.

Options considered:

| Topic | Options |
|---|---|
| How to call APIs | **SDKs** (`anthropic`, `openai`, `google-genai`): typed, handle retries; 3 deps. **Raw HTTP** (`httpx`): 1 dep, full control; you hand-write request/response shapes. |
| Dependencies | **Install all three SDKs**: simple, heavier install. **Lazy import**: only the chosen provider's SDK needed; clear error if missing. |
| Gemini key var | **`GEMINI_API_KEY`**: Google's current docs name. **`GOOGLE_API_KEY`**: also read by the SDK and takes precedence if both are set. |
| File layout | **One `llm_client.py`**: everything in one place, ~250 lines. **`llm_client/` package**: one file per provider + `base.py` + `factory.py`; easier to read each translator. |

Config impact: `config.PROVIDER_KEY_VARS` gains a `gemini` entry. Existing
config/cli tests stay valid; new tests cover the gemini key var.

### Decision 3: Agent loop: own loop, SDK helper, or framework?

| Option | Pros | Cons |
|---|---|---|
| **A. Hand-written tool-calling loop** | Fully explainable in the review; you control budgets, phases, logging | More code (~100–150 lines) |
| **B. Provider SDK's tool-runner helper** | Less code | Less control over phases/budgets/logging; harder to explain internals |
| **C. Framework (LangGraph, LangChain, etc.)** | Built-in graph/state | Heavy dependency, more magic; spec stresses "you designed and built" and explaining the loop |

### Decision 4: Planning: separate phase or one loop?

| Option | Pros | Cons |
|---|---|---|
| **A. Separate plan phase with read-only tools, then edit phase** | Guarantees "plan before editing"; plan is clearly visible in log | Two prompts; plan may need updating mid-edit |
| **B. Single loop, system prompt says "plan first"** | Simpler | Model can skip or blur the plan; harder to prove in the log |

### Decision 5: How the model edits files

| Option | Pros | Cons |
|---|---|---|
| **A. `edit_file(path, old_text, new_text)`: exact unique match replace** | Small, focused diffs; fails loudly if text not found or not unique | Model must quote text exactly; occasional retries |
| **B. `write_file(path, content)`: whole file** | Simple; good for new files | Easy to clobber unrelated code; big token cost |
| **C. Apply unified diff patches** | Compact | Models often produce malformed patches; harder to debug |
| **A + B (B only for new files)** | Focused edits plus file creation | Two tools to explain |

### Decision 6: Which commands may run?

| Option | Pros | Cons |
|---|---|---|
| **A. Fixed allowlist (only the detected/configured test + lint commands)** | Safest; easy to defend in review | Model can't run ad-hoc useful commands |
| **B. Model proposes any command; denylist blocks dangerous ones (`rm`, `git push`, `curl`, `sudo`…)** | Flexible | Denylists are always incomplete |
| **C. Model proposes; human approves each command (skip with `--yes`)** | Safe and flexible | Interactive; slower; not great for a recorded run |

### Decision 7: How to find the test command

| Option | Pros | Cons |
|---|---|---|
| **A. Heuristics** (pyproject/pytest.ini → `pytest`; package.json `scripts.test` → `npm test`; Makefile `test` target…) | Deterministic, explainable | Misses unusual setups |
| **B. Ask the model after it reads README** | Handles odd repos | Non-deterministic; may invent commands |
| **C. `--test-cmd` flag overrides; else A; else B** | Covers all cases | More branches |

### Decision 8: Pre-existing uncommitted changes in the target repo

| Option | Pros | Cons |
|---|---|---|
| **A. Refuse to start if the tree is dirty** | Simplest guarantee | Annoying for real use |
| **B. Allow start, but block edits to already-dirty files** | Preserves user work; still usable | Can block a legit task touching that file |
| **C. Work on a new git branch / worktree** | Clean separation; easy diff | More git operations; must not lose user's uncommitted changes when switching |

(Stashing user changes is excluded: it risks losing them.)

### Decision 9: Ambiguous tasks

| Option | Pros | Cons |
|---|---|---|
| **A. Ask the user in the terminal, then continue** | Matches "ask for clarification" | Blocks non-interactive runs |
| **B. State the assumption in the plan and continue** | Never blocks | May build the wrong thing |
| **C. A by default, B when `--non-interactive`** | Both behaviours | One more flag |

### Decision 10: Budgets

Need values for: max total tool calls (e.g. 30–50), max repair attempts (e.g. 2–3),
command timeout (e.g. 60–120s), max chars of tool output sent back to the model
(e.g. 8–12k). Lower = cheaper and safer; higher = more tasks succeed.

### Decision 11: Log format

| Option | Pros | Cons |
|---|---|---|
| **A. Plain readable text** | What reviewers read | Hard to process |
| **B. JSONL events + rendered text view** | Machine-readable and human-readable; report can be built from JSONL | Slightly more code |

### Decision 12: Distinguishing pre-existing vs new test failures

| Option | Pros | Cons |
|---|---|---|
| **A. Compare exit code only** | Trivial | Can't tell old failures from new |
| **B. Parse failing test IDs from output (e.g. pytest `FAILED x::y`), compare sets with baseline** | Meets spec's "distinguish failures" | Parser per test runner |
| **C. B with fallback to A for unknown runners** | Robust | Two paths |

### Decision 13: Clearing old tool results

| Option | Pros | Cons |
|---|---|---|
| **A. Keep the last N results, clear older ones over a size cutoff (chosen: N=6, 200 chars)** | Recent work stays intact; short results still show what happened | Model may re-read a file |
| B. Clear everything from earlier phases | Simpler rule | Drops context the model still uses |

Done on a copy, so `self.messages` and logs keep everything.

### Decision 14: Summarizing a history that got too big

| Question | Chosen | Alternative |
|---|---|---|
| Trigger | **A**: provider's `input_tokens` of the last reply > 50k; chars/4 estimate when 0 | B: character count only |
| Summary content | **A**: model summary (labelled not checked) + facts the agent tracked | B: model text only (unverified) |
| New history | **A**: one user message replacing everything | B: summary + last few messages (risks splitting tool call/result pairs and Gemini thought signatures) |
| Limit | max 3 summaries per run | unlimited (could loop) |

Not yet confirmed against the real Gemini API: the summary request is a user message straight after tool results.

### Decision 15: Skills

| Question | Chosen | Alternative |
|---|---|---|
| Location | **A**: agent's own `mini_agent/skills/` only | B: also the target repo (prompt-injection path) |
| Format | **A**: folder per skill with `SKILL.md`, `---` header with `name` (= folder) and one-line `description` | B: names only |
| Tool | `load_skill(name)`: read-only, every phase, counts toward the tool budget; offered only when skills exist | separate budget |
| After a summary | **A**: skill list repeated; loaded skill names listed as facts | B: paste full skill text into the summary |

### Decision 16: Repo memory

| Question | Chosen | Alternative |
|---|---|---|
| Which file | **A**: `<folder>-<sha256 of full path>.md`: easy to find, predictable | B: keyed by first commit (survives moves and re-clones) |
| When notes may be saved | edit and repair phases only (`save_note` not offered while planning) | every phase |
| Limits | 3 new notes per run; newest 10 kept and all shown; one line, 200 chars; secret-looking notes refused | larger file, show a subset |
| How shown | first message and summary message, labelled "may be outdated, not checked; the code wins" | as plain instructions (notes are model-written from repo text, so a prompt-injection path) |

### Decision 17: Helper agent

| Question | Chosen | Alternative |
|---|---|---|
| Tools | `list_files`, `search`, `read_file` only; fresh history with the question + repo context | share the main history (defeats the point) |
| Budget | each question costs 1 main call; the helper has its own 8 calls; max 2 questions per run | helper calls drawn from the main 30 |
| Answer | text cut to 1,500 chars, labelled "not checked"; the main agent reads files itself before editing | trusted as fact |
| Failure | model error, no answer or calls used up → tool error to the main agent; run continues | stop the run |
| Tool list | `ask_helper` stays offered after the limit (returns an error), so declared tools never change mid-run (Gemini) | drop it from the list |

---

## 6. Safety checklist (maps to spec section 5)

| Spec requirement | Where enforced |
|---|---|
| Only inside the repo | `workspace.resolve_path()` on every tool call |
| No destructive / unrelated commands | `command_runner` policy (Decision 6), no shell |
| Bounded loop | `agent_loop` budgets (Decision 10) |
| Preserve existing changes | `workspace.require_clean_tree()`: refuse to start on a dirty tree (Decision 8) |
| No secrets in logs/code | `config` reads env only; `run_log` redaction; `.env` and `logs/` in `.gitignore` |
| No false success claims | `reporter` uses `CommandResult` data, not model text |

---

## 7. Submission layout (spec section 7)

```
mini-agent/
  mini_agent/          agent source
  README.md            setup, config, example command, cost note
  notes/architecture.md
  submission/
    sample_run.log
    starter_repo.patch git diff of the target repo (kept separate)
    limitation.md      one failure + how to improve
```

---

## 8. Consequences of the choices (to remember while building)

- **Decision 8/8b:** after a run, the repo is left on `agent/<slug>` with the changes committed. A second run starts from that branch (current branch), not from main, unless you switch back yourself. Patch for submission = `git diff <base_commit>..agent/<slug>`. `git add --all` also commits stray files tests create if the target repo doesn't gitignore them. Test runs can create files (`__pycache__`, `.pytest_cache`); if the target repo doesn't gitignore them, they show up as untracked in the diff.
- **Decision 2:** all three providers (Gemini, Anthropic, OpenAI) are built behind one factory; four sub-decisions remain (see "llm_client design").
- **Decision 6/7:** repos whose tests need another command (e.g. `pytest -q`, `yarn test`) can't be checked until it's added to `ALLOWED_COMMANDS`. `python`/`pytest` resolve from the PATH the agent runs with, so the target repo's dependencies must be installed there. Allowed commands still run repo code (`conftest.py`, `package.json` scripts).
- **Decision 7 (other languages):** with `--non-interactive` nobody can confirm a suggested command, so it is not run and the report says the change is unverified.
- **Decision 9:** the sample run for submission needs either a task that isn't ambiguous or `--non-interactive`.

## 9. Suggested build order (one module at a time)

1. `config` + `cli` (skeleton that parses args)
2. `workspace` (path guard + git snapshot) with tests
3. `command_runner`
4. `tools`
5. `repo_inspector`
6. `llm_client`
7. `run_log`
8. `agent_loop` (explore/plan → edit)
9. `verifier` + repair loop
10. `reporter`
11. README, sample run, patch, limitation note

### Changes after real runs
- Model calls: 120s request timeout; 503/429 retried twice (2s, 5s waits), each retry logged.
- Decision 8b amended: if the run changes nothing, switch back to the starting branch and delete the empty agent branch. Otherwise the agent still never switches back.

