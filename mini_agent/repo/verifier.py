"""Runs the test command and compares results with the baseline taken before any edit.

Failing test names come from pytest's "short test summary info" lines (FAILED / ERROR).
When names cannot be read (npm, other tools, crashes), only exit codes are compared,
so any failure after the edit counts as new.
"""

from dataclasses import asdict

from mini_agent.repo.command_runner import CommandNotAllowed
from mini_agent.models import CommandResult, Comparison, TestOutcome
from mini_agent.output.run_log import format_command_body

PASS = "pass"
NO_NEW_FAILURES = "no_new_failures"
NEW_FAILURES = "new_failures"

SUMMARY_HEADER = "short test summary info"
FAILURE_PREFIXES = ["FAILED ", "ERROR "]


def parse_failures(output):
    """Return failing test ids from pytest's short summary, in order, without duplicates.

    "FAILED test_calc.py::test_average - assert 6.0 == 4" gives "test_calc.py::test_average".
    """
    failures = []
    in_summary = False
    for line in output.splitlines():
        if SUMMARY_HEADER in line:
            in_summary = True
            continue
        if not in_summary:
            continue
        if line.startswith("="):
            break  # the closing "=== 2 failed in 0.02s ===" line
        for prefix in FAILURE_PREFIXES:
            if line.startswith(prefix):
                test_id = line.removeprefix(prefix).split(" - ", 1)[0].strip()
                if test_id and test_id not in failures:
                    failures.append(test_id)
    return failures


def outcome_from_result(result):
    passed = not result.error and not result.timed_out and result.exit_code == 0
    failures = []
    if not passed:
        failures = parse_failures(result.stdout + "\n" + result.stderr)
    return TestOutcome(
        command_result=result,
        passed=passed,
        failures=tuple(failures),
        names_known=passed or bool(failures),
    )


def compare(baseline, after):
    """Compare an after-edit run with the baseline. baseline may be None if it could not run."""
    if after.passed:
        fixed = ()
        if baseline is not None:
            fixed = baseline.failures
        return Comparison(status=PASS, new_failures=(), still_failing=(), fixed=fixed, names_known=True)

    names_known = baseline is not None and baseline.names_known and after.names_known
    if not names_known:
        # Can't tell old from new; any failure after the edit counts as new.
        return Comparison(
            status=NEW_FAILURES,
            new_failures=after.failures,
            still_failing=(),
            fixed=(),
            names_known=False,
        )

    new_failures = []
    still_failing = []
    for test_id in after.failures:
        if test_id in baseline.failures:
            still_failing.append(test_id)
        else:
            new_failures.append(test_id)
    fixed = []
    for test_id in baseline.failures:
        if test_id not in after.failures:
            fixed.append(test_id)

    status = NO_NEW_FAILURES
    if new_failures:
        status = NEW_FAILURES
    return Comparison(
        status=status,
        new_failures=tuple(new_failures),
        still_failing=tuple(still_failing),
        fixed=tuple(fixed),
        names_known=True,
    )


def describe_outcome(outcome):
    """One line for the model and the log."""
    if outcome.passed:
        return "all tests passed"
    result = outcome.command_result
    if result.error:
        return f"the test command could not start ({result.error})"
    if result.timed_out:
        return "the test command timed out"
    if outcome.failures:
        return f"{len(outcome.failures)} failing: {', '.join(outcome.failures)}"
    return f"the test command failed with exit code {result.exit_code} (failing test names not readable)"


def describe_comparison(comparison):
    if comparison.status == PASS:
        if comparison.fixed:
            return f"all tests pass; fixed: {', '.join(comparison.fixed)}"
        return "all tests pass"
    if not comparison.names_known:
        return "tests fail and old vs new failures cannot be told apart"
    parts = []
    if comparison.new_failures:
        parts.append(f"new failures: {', '.join(comparison.new_failures)}")
    if comparison.still_failing:
        parts.append(f"failing before too: {', '.join(comparison.still_failing)}")
    if comparison.fixed:
        parts.append(f"fixed: {', '.join(comparison.fixed)}")
    return "; ".join(parts)


class Verifier:
    def __init__(self, command_runner, log):
        self.command_runner = command_runner
        self.log = log

    def run(self, command, phase):
        """Run the test command once, log the full output, return a TestOutcome."""
        try:
            result = self.command_runner.run(command)
        except CommandNotAllowed as error:
            result = CommandResult(
                command=command,
                exit_code=None,
                stdout="",
                stderr="",
                duration_seconds=0.0,
                timed_out=False,
                error=str(error),
            )
        outcome = outcome_from_result(result)
        command_data = asdict(result)
        self.log.event(
            "test",
            phase,
            f"{command} -> {describe_outcome(outcome)}",
            body=format_command_body(command_data),
            data={
                "command": command_data,
                "passed": outcome.passed,
                "failures": list(outcome.failures),
                "names_known": outcome.names_known,
            },
        )
        return outcome
