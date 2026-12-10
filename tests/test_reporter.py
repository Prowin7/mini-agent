from mini_agent.models import CommandResult, RunResult
from mini_agent.output.reporter import build_report
from mini_agent.repo.verifier import compare, outcome_from_result

FAILING_OUTPUT = """=== short test summary info ===
FAILED test_calc.py::test_average - assert 6.0 == 4
=== 1 failed ===
"""


def command_result(exit_code, stdout=""):
    return CommandResult(
        command="python -m pytest",
        exit_code=exit_code,
        stdout=stdout,
        stderr="",
        duration_seconds=0.25,
        timed_out=False,
    )


def make_result(**overrides):
    baseline = outcome_from_result(command_result(1, FAILING_OUTPUT))
    after = outcome_from_result(command_result(0, "1 passed"))
    fields = {
        "status": "done",
        "plan": {
            "summary": "Divide by len(numbers).",
            "steps": ["edit calc.py"],
            "files_to_change": ["calc.py"],
            "test_command": "",
            "assumptions": ["list is non-empty"],
            "questions": [],
        },
        "test_command": "python -m pytest",
        "test_command_note": "Python repo; 'python' found on PATH.",
        "test_runs": (after.command_result,),
        "repair_attempts": 0,
        "tool_calls_used": 4,
        "questions_and_answers": (),
        "model_summary": "Fixed it. All tests pass.",
        "branch": "agent/fix-average",
        "commit": "3d667b4df648f0d1",
        "text_log": "logs/run.log",
        "jsonl_log": "logs/run.jsonl",
        "baseline": baseline,
        "comparison": compare(baseline, after),
        "task": "Fix average",
        "start_branch": "master",
        "start_commit": "34d39ae1ad11aaaa",
        "patch_path": "logs/run.patch",
    }
    fields.update(overrides)
    return RunResult(**fields)


def test_report_states_status_changes_and_tests_from_evidence():
    report = build_report(make_result(), [("M", "calc.py")], 30, 3)
    assert "Status: **done** - Tests ran after the change and all passed." in report
    assert "- modified: calc.py" in report
    assert "Started from: master at 34d39ae1ad11" in report
    assert "Before the change: exit code 1 in 0.2s, 1 failing: test_calc.py::test_average" in report
    assert "After the change, run 1: exit code 0 in 0.2s" in report
    assert "fixed: test_calc.py::test_average" in report
    assert "Tool calls: 4 of 30" in report
    assert "Patch: logs/run.patch" in report


def test_model_words_are_labelled_not_verified():
    report = build_report(make_result(), [("M", "calc.py")], 30, 3)
    assert "## The model's own summary (not verified)" in report
    assert "> Fixed it. All tests pass." in report
    assert "## Plan (the model's words, made before editing)" in report


def test_files_come_from_git_not_the_plan():
    # The plan says calc.py would change, but git shows nothing changed.
    report = build_report(make_result(commit=None, patch_path=""), [], 30, 3)
    assert "No files changed." in report
    assert "no commit: no files changed" in report
    assert "- modified: calc.py" not in report


def test_unverified_run_says_why():
    result = make_result(
        status="unverified",
        test_command=None,
        test_command_note="The user did not approve 'cargo test'.",
        test_runs=(),
        baseline=None,
        comparison=None,
    )
    report = build_report(result, [("M", "src/main.rs")], 30, 3)
    assert "Not tested." in report
    assert "did not approve 'cargo test'" in report
    assert "The change was not tested" in report


def test_stop_reason_and_questions_are_listed():
    result = make_result(
        status="budget_exhausted",
        error="Tool call budget of 30 used up.",
        questions_and_answers=(("Keep the old name?", ""),),
    )
    report = build_report(result, [("A", "new.py"), ("D", "old.py")], 30, 3)
    assert "Stopped because: Tool call budget of 30 used up." in report
    assert "- Keep the old name? -> not answered" in report
    assert "- added: new.py" in report
    assert "- deleted: old.py" in report


# --- Unresolved issues ---

def unresolved_part(report):
    return report.split("## Unresolved issues\n", 1)[1]


def test_unresolved_is_last_and_empty_on_clean_run():
    report = build_report(make_result(), [("M", "calc.py")], 30, 3)
    assert report.rstrip().endswith("## Unresolved issues\nNone.")


def test_unresolved_lists_new_and_old_failing_tests():
    baseline = outcome_from_result(command_result(1, FAILING_OUTPUT))
    after_output = """=== short test summary info ===
FAILED test_calc.py::test_average - assert 6.0 == 4
FAILED test_calc.py::test_sum - assert 1 == 2
=== 2 failed ===
"""
    after = outcome_from_result(command_result(1, after_output))
    result = make_result(
        status="tests_failing",
        test_runs=(after.command_result,),
        comparison=compare(baseline, after),
        repair_attempts=3,
    )
    unresolved = unresolved_part(build_report(result, [("M", "calc.py")], 30, 3))
    assert "- Failing test (new, broken by the change): test_calc.py::test_sum" in unresolved
    assert "- Failing test (failed before the change too): test_calc.py::test_average" in unresolved


def test_unresolved_unreadable_failures_use_exit_code():
    after = outcome_from_result(command_result(1, "npm ERR! Test failed."))
    result = make_result(status="tests_failing", test_runs=(after.command_result,), comparison=compare(None, after))
    unresolved = unresolved_part(build_report(result, [("M", "index.js")], 30, 3))
    assert "Tests fail after the change (exit code 1 in 0.2s); failing test names could not be read." in unresolved


def test_unresolved_untested_changes_with_reason():
    result = make_result(
        status="unverified",
        test_command=None,
        test_command_note="The user did not approve 'cargo test'.",
        test_runs=(),
        baseline=None,
        comparison=None,
    )
    unresolved = unresolved_part(build_report(result, [("M", "src/main.rs"), ("A", "src/util.rs")], 30, 3))
    assert "- Untested changes: src/main.rs, src/util.rs (The user did not approve 'cargo test'.)" in unresolved


def test_unresolved_early_stop_and_unanswered_question():
    result = make_result(
        status="error",
        error="Gemini API error 503 UNAVAILABLE: overloaded",
        test_runs=(),
        comparison=None,
        questions_and_answers=(("Keep the old name?", ""), ("Which file?", "calc.py")),
    )
    unresolved = unresolved_part(build_report(result, [("M", "calc.py")], 30, 3))
    assert "- Untested changes: calc.py (the run stopped before tests ran after the change)" in unresolved
    assert "- Stopped early (error): Gemini API error 503 UNAVAILABLE: overloaded" in unresolved
    assert "- Unanswered question: Keep the old name?" in unresolved
    assert "Which file?" not in unresolved


def test_no_changes_means_nothing_untested():
    result = make_result(status="unverified", test_command=None, test_runs=(), baseline=None, comparison=None)
    assert "Untested changes" not in unresolved_part(build_report(result, [], 30, 3))
