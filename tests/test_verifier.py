import io

import pytest

from mini_agent.models import CommandResult
from mini_agent.output.run_log import RunLog
from mini_agent.repo.verifier import (
    NEW_FAILURES,
    NO_NEW_FAILURES,
    PASS,
    Verifier,
    compare,
    describe_comparison,
    outcome_from_result,
    parse_failures,
)

# Captured from the real demo repo (two failing tests).
PYTEST_OUTPUT = """============================= test session starts ==============================
collected 2 items

test_calc.py FF                                                          [100%]

=================================== FAILURES ===================================
_________________________________ test_average _________________________________
E       assert 6.0 == 4
=========================== short test summary info ============================
FAILED test_calc.py::test_average - assert 6.0 == 4
FAILED test_calc.py::test_average_single - ZeroDivisionError: division by zero
============================== 2 failed in 0.02s ===============================
"""


def result(exit_code=1, stdout="", error="", timed_out=False):
    return CommandResult(
        command="python -m pytest",
        exit_code=exit_code,
        stdout=stdout,
        stderr="",
        duration_seconds=0.1,
        timed_out=timed_out,
        error=error,
    )


def summary(*lines):
    return "=== short test summary info ===\n" + "\n".join(lines) + "\n=== done ===\n"


# --- parse_failures ---

def test_parses_real_pytest_summary():
    assert parse_failures(PYTEST_OUTPUT) == ["test_calc.py::test_average", "test_calc.py::test_average_single"]


def test_parses_collection_errors():
    output = summary("ERROR tests/test_broken.py - ImportError: no module named x")
    assert parse_failures(output) == ["tests/test_broken.py"]


def test_keeps_parametrized_ids_with_spaces():
    output = summary("FAILED test_x.py::test_add[a b] - assert 1 == 2")
    assert parse_failures(output) == ["test_x.py::test_add[a b]"]


def test_ignores_failed_lines_outside_the_summary():
    output = "FAILED something printed by the app\n" + summary("FAILED test_a.py::test_one")
    assert parse_failures(output) == ["test_a.py::test_one"]


def test_no_summary_means_no_names():
    assert parse_failures("npm ERR! Test failed.\n") == []


# --- outcome_from_result ---

def test_passing_run():
    outcome = outcome_from_result(result(exit_code=0, stdout="2 passed"))
    assert outcome.passed
    assert outcome.names_known


def test_failing_run_with_names():
    outcome = outcome_from_result(result(stdout=PYTEST_OUTPUT))
    assert not outcome.passed
    assert len(outcome.failures) == 2
    assert outcome.names_known


def test_failing_run_without_names():
    outcome = outcome_from_result(result(stdout="npm ERR! Test failed."))
    assert not outcome.passed
    assert not outcome.names_known


def test_timeout_and_start_error_are_failures():
    assert not outcome_from_result(result(exit_code=None, timed_out=True)).passed
    assert not outcome_from_result(result(exit_code=None, error="Could not start")).passed


# --- compare ---

def outcome_with(*failures):
    if not failures:
        return outcome_from_result(result(exit_code=0))
    lines = []
    for test_id in failures:
        lines.append(f"FAILED {test_id} - boom")
    return outcome_from_result(result(stdout=summary(*lines)))


def test_all_pass_lists_fixed_tests():
    comparison = compare(outcome_with("t.py::a"), outcome_with())
    assert comparison.status == PASS
    assert comparison.fixed == ("t.py::a",)


def test_same_old_failures_are_not_new():
    comparison = compare(outcome_with("t.py::a", "t.py::b"), outcome_with("t.py::b"))
    assert comparison.status == NO_NEW_FAILURES
    assert comparison.still_failing == ("t.py::b",)
    assert comparison.fixed == ("t.py::a",)


def test_new_failure_is_found():
    comparison = compare(outcome_with("t.py::a"), outcome_with("t.py::a", "t.py::c"))
    assert comparison.status == NEW_FAILURES
    assert comparison.new_failures == ("t.py::c",)
    assert comparison.still_failing == ("t.py::a",)


def test_breaking_a_passing_suite_is_new():
    comparison = compare(outcome_with(), outcome_with("t.py::a"))
    assert comparison.status == NEW_FAILURES
    assert comparison.new_failures == ("t.py::a",)


def test_unknown_names_fall_back_to_exit_code():
    before = outcome_from_result(result(stdout="npm ERR!"))
    after = outcome_from_result(result(stdout="npm ERR!"))
    comparison = compare(before, after)
    assert comparison.status == NEW_FAILURES
    assert not comparison.names_known
    assert "cannot be told apart" in describe_comparison(comparison)


def test_missing_baseline_counts_failures_as_new():
    assert compare(None, outcome_with("t.py::a")).status == NEW_FAILURES


# --- Verifier.run ---

class FakeRunner:
    def __init__(self, command_result):
        self.command_result = command_result

    def run(self, command):
        return self.command_result


@pytest.fixture
def log(tmp_path):
    run_log = RunLog([], tmp_path, io.StringIO())
    yield run_log
    run_log.close()


def test_run_logs_failures(log):
    outcome = Verifier(FakeRunner(result(stdout=PYTEST_OUTPUT)), log).run("python -m pytest", "baseline")
    assert outcome.failures == ("test_calc.py::test_average", "test_calc.py::test_average_single")
    events = log.jsonl_path.read_text()
    assert "test_calc.py::test_average_single" in events
    assert '"phase": "baseline"' in events
