# A failure I hit, and how I would improve the agent

## What happened

Running the agent on a calculator repo with the task
*"make divide by zero raise a clear error and add tests"* failed three times in a row, each
time for a reason outside the agent's own logic: the model API.

1. **Hang.** The first run sat on its first Gemini call for minutes with no output. The client
   set no request timeout, so one stuck HTTP call could block the run forever, which broke the
   "bounded loop" promise even though tool calls and repairs were capped.
2. **Overload.** After I added a 120s timeout, Gemini answered `503 UNAVAILABLE` ("high demand").
   The run stopped cleanly as `error`, but one temporary error ended the whole task.
3. **Timeout after edits.** With retries added (503/429 retried twice, after 2s and 5s), the next
   run got through planning and made a correct edit (`ValueError("Cannot divide by zero")` plus
   two tests), but the following model call timed out. The run stopped before the agent's own
   test run, so the report says the change is **untested**. This is accurate, but less useful
   than it could be (`sample-runs/run-2-divide-by-zero/`).

What held up: no crash, no false claim. The report listed the changed files from git, showed
"After the change: not run", and put "Untested changes" and "Stopped early" under
*Unresolved issues*. The user's `master` branch was untouched.

A second, smaller bug came out while packaging the submission: the agent's saved `.patch` was
corrupt (`git apply` rejected it), because the helper that runs git trimmed trailing whitespace,
which removed the single space that marks a blank context line. Fixed, and a test now checks that
the patch applies.

## How I would improve it

- **Always verify after edits.** When a run stops on a model error or refusal after files changed,
  still run the test command once (it is local and fast), as the agent already does after a
  budget stop. The report would then hold real test evidence instead of "untested".
- **Resume instead of restart.** Persist the conversation and the agent branch, so a rerun can
  continue from the last completed step instead of failing on "branch already exists".
- **Stream model replies.** Streaming would separate "slow but working" from "stuck", so long
  answers are not cut off by a fixed timeout.
- **A second provider.** Messages already use neutral types (`models.py`); adding an Anthropic or
  OpenAI client would allow falling back when one API is overloaded.

## Other known limitations

- Failing test names are read only from pytest's summary. For other test tools, the agent
  compares exit codes only, so an old failure counts as new.
- Only one commit is made, at the end; an interrupted run (Ctrl-C) leaves its edits uncommitted
  on the agent branch.
- The allowlist is exact-match, so the agent cannot run a single test file (`pytest tests/x.py`);
  it always runs the whole suite.
