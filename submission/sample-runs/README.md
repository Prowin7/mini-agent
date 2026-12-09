# Sample execution logs

Real runs against the Gemini API, copied unchanged from `logs/`. Each `.log` is the readable
execution log; each `.jsonl` holds the same events with full command output.

## Run 1: `run-1-average-bug/` — complete success

- Repo: tiny Python repo, `average()` divided by `len(numbers) - 1`; 2 failing tests.
- Task: *"Fix the bug in average so the tests pass"*
- Shows: plan phase reading both files → `submit_plan` → one `edit_file` → the model runs pytest
  itself → the agent's own verify run passes → status `done`, one commit on the agent branch.
- 4 tool calls, 0 repairs, about 6.9k input / 0.5k output tokens.
- Made before the reporter existed, so it has no `-report.md`; the final summary was printed
  in the old one-line format and is not in the log.

## Run 2: `run-2-divide-by-zero/` — real edit, stopped by the model API

- Repo: calculator with a README, 6 tests and 3 unrelated bugs (`subtract`, `power`, `percent`).
- Task: *"make divide by zero raise a clear error and add tests"*
- Shows: two logged 503 retries → plan that explicitly leaves the unrelated bugs alone →
  baseline test run naming the 3 pre-existing failures → edits to `calculator.py` and
  `tests/test_calculator.py` → the next model call timed out after 120s → status `error`.
- `-report.md` is the final report the agent printed: changes from git, baseline result,
  "After the change: not run", and *Unresolved issues* listing the untested changes.
- The report links to the patch in `logs/`; that copy was written by an older build with a
  whitespace bug and does not apply. Use `../target-repo.patch` (made with `git diff`).
- See `../LIMITATION.md` for what this run taught me.

## Demo script: `run_demo.py`

Runs the agent with low limits (keep 2 tool results, summarize at 5k tokens, 1 summary) so a small
repo shows all five context features in the log. Usage is in the file.

Not yet recorded: the first demo run (2026-12-10) hit Gemini's free-tier limit of 20 requests a day
after loading two skills and starting a helper question. Runs 3 and 4 (one saving a note, the next
showing it) will be added when the quota resets.
