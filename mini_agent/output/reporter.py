"""Builds the final report from recorded evidence only.

Facts come from git (files changed) and real command results (exit codes, failing tests).
The model's plan and its own summary are shown in clearly labelled sections and never
used as evidence for anything else in the report.
"""

from mini_agent.repo.verifier import describe_comparison, describe_outcome

EARLY_STOP_STATUSES = ["budget_exhausted", "refused", "error"]

STATUS_MEANINGS = {
    "done": "Tests ran after the change and all passed.",
    "tests_failing": "Tests still fail with failures the change introduced (or that could not be told apart).",
    "old_failures_remain": "No new failures, but tests that failed before the change still fail.",
    "unverified": "The change was not tested: no test command could run.",
    "budget_exhausted": "Stopped: the tool call budget ran out.",
    "refused": "Stopped: the model refused to continue.",
    "error": "Stopped: the model could not be reached or returned an error.",
}
CHANGE_KINDS = {
    "A": "added",
    "M": "modified",
    "D": "deleted",
    "R": "renamed",
    "C": "copied",
    "T": "type changed",
}


def build_report(result, changed_files, max_tool_calls, max_repair_attempts):
    """Return the report as Markdown text.

    changed_files: (status letter, path) pairs from git, start commit to agent commit.
    """
    lines = ["# Mini-agent report", ""]
    lines.append(f"- Task: {result.task}")
    lines.append(f"- Status: **{result.status}** - {STATUS_MEANINGS.get(result.status, 'unknown status')}")
    lines.append(f"- Started from: {result.start_branch} at {result.start_commit[:12]}")
    if result.commit:
        lines.append(f"- Changes committed on: {result.branch} at {result.commit[:12]}")
    elif result.branch_deleted:
        lines.append(f"- No files changed: deleted the empty branch {result.branch}; repo is back on {result.start_branch}")
    else:
        lines.append(f"- Branch: {result.branch} (no commit: no files changed)")
    lines.append("")

    lines.extend(changes_section(changed_files, result.patch_path))
    lines.extend(tests_section(result))
    lines.extend(plan_section(result.plan, result.questions_and_answers))
    lines.extend(model_summary_section(result.model_summary))

    lines.append("## Limits used")
    lines.append(f"- Tool calls: {result.tool_calls_used} of {max_tool_calls}")
    lines.append(f"- Repair attempts: {result.repair_attempts} of {max_repair_attempts}")
    if result.error:
        lines.append(f"- Stopped because: {result.error}")
    lines.append("")

    lines.append("## Files")
    lines.append(f"- Log: {result.text_log}")
    lines.append(f"- Event record: {result.jsonl_log}")
    if result.patch_path:
        lines.append(f"- Patch: {result.patch_path}")
    lines.append("")

    lines.extend(unresolved_section(result, changed_files))
    return "\n".join(lines) + "\n"


def unresolved_section(result, changed_files):
    """What is still open, from real results only: test runs, git changes, status, questions."""
    issues = []
    issues.extend(failing_test_issues(result))

    if changed_files and not result.test_runs:
        changed_paths = []
        for status, path in changed_files:
            changed_paths.append(path)
        reason = result.test_command_note
        if result.test_command is not None:
            reason = "the run stopped before tests ran after the change"
        issues.append(f"Untested changes: {', '.join(changed_paths)} ({reason})")

    if result.status in EARLY_STOP_STATUSES:
        issues.append(f"Stopped early ({result.status}): {result.error or STATUS_MEANINGS[result.status]}")

    for question, answer in result.questions_and_answers:
        if not answer:
            issues.append(f"Unanswered question: {question}")

    lines = ["## Unresolved issues"]
    if not issues:
        lines.append("None.")
    for issue in issues:
        lines.append(f"- {issue}")
    return lines


def failing_test_issues(result):
    """Failures in the last test run after the change, if it failed."""
    if not result.test_runs or result.comparison is None or result.comparison.status == "pass":
        return []
    last_run = result.test_runs[-1]
    comparison = result.comparison
    if not comparison.names_known:
        return [f"Tests fail after the change ({format_run(last_run)}); failing test names could not be read."]
    issues = []
    for test_id in comparison.new_failures:
        issues.append(f"Failing test (new, broken by the change): {test_id}")
    for test_id in comparison.still_failing:
        issues.append(f"Failing test (failed before the change too): {test_id}")
    return issues


def changes_section(changed_files, patch_path):
    lines = ["## Changes (from git)"]
    if not changed_files:
        lines.append("No files changed.")
    for status, path in changed_files:
        lines.append(f"- {CHANGE_KINDS.get(status, status)}: {path}")
    lines.append("")
    return lines


def tests_section(result):
    lines = ["## Tests (from real command output)"]
    if result.test_command is None:
        lines.append("Not tested.")
        if result.test_command_note:
            lines.append(f"Reason: {result.test_command_note}")
        lines.append("")
        return lines

    lines.append(f"- Command: `{result.test_command}` ({result.test_command_note})")
    if result.baseline is not None:
        lines.append(f"- Before the change: {format_run(result.baseline.command_result)}, {describe_outcome(result.baseline)}")
    if not result.test_runs:
        lines.append("- After the change: not run.")
    run_number = 0
    for command_result in result.test_runs:
        run_number += 1
        lines.append(f"- After the change, run {run_number}: {format_run(command_result)}")
    if result.comparison is not None:
        lines.append(f"- Compared with before: {describe_comparison(result.comparison)}")
    lines.append("")
    return lines


def format_run(command_result):
    if command_result.error:
        return "could not start"
    if command_result.timed_out:
        return f"timed out after {command_result.duration_seconds:.1f}s"
    return f"exit code {command_result.exit_code} in {command_result.duration_seconds:.1f}s"


def plan_section(plan, questions_and_answers):
    lines = ["## Plan (the model's words, made before editing)"]
    if not plan:
        lines.append("No plan was made.")
        lines.append("")
        return lines
    lines.append(plan["summary"] or "(no summary)")
    for title, key in [("Steps", "steps"), ("Assumptions", "assumptions")]:
        if plan[key]:
            lines.append("")
            lines.append(f"{title}:")
            for item in plan[key]:
                lines.append(f"- {item}")
    if questions_and_answers:
        lines.append("")
        lines.append("Questions:")
        for question, answer in questions_and_answers:
            lines.append(f"- {question} -> {answer or 'not answered'}")
    lines.append("")
    return lines


def model_summary_section(model_summary):
    lines = ["## The model's own summary (not verified)"]
    if not model_summary.strip():
        lines.append("(none)")
    for line in model_summary.strip().splitlines():
        lines.append(f"> {line}")
    lines.append("")
    return lines
