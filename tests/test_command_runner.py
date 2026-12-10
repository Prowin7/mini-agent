import sys

import pytest

from mini_agent.repo.command_runner import CommandNotAllowed, CommandRunner

PYTHON = sys.executable


def make_runner(tmp_path, allowed, timeout_seconds=10):
    return CommandRunner(tmp_path, allowed, timeout_seconds)


def test_runs_allowed_command_and_captures_output(tmp_path):
    command = f"{PYTHON} -c \"print('hello')\""
    result = make_runner(tmp_path, [command]).run(command)
    assert result.exit_code == 0
    assert result.stdout.strip() == "hello"
    assert not result.timed_out


def test_captures_failure_exit_code_and_stderr(tmp_path):
    command = f"{PYTHON} -c \"import sys; sys.stderr.write('boom'); sys.exit(3)\""
    result = make_runner(tmp_path, [command]).run(command)
    assert result.exit_code == 3
    assert "boom" in result.stderr


def test_runs_in_repo_directory(tmp_path):
    command = f"{PYTHON} -c \"import os; print(os.getcwd())\""
    result = make_runner(tmp_path, [command]).run(command)
    assert result.stdout.strip() == str(tmp_path.resolve())


def test_rejects_command_not_on_allowlist(tmp_path):
    runner = make_runner(tmp_path, ["pytest"])
    with pytest.raises(CommandNotAllowed, match="allowlist"):
        runner.run("rm -rf /")


def test_rejects_extra_arguments(tmp_path):
    runner = make_runner(tmp_path, ["pytest"])
    with pytest.raises(CommandNotAllowed):
        runner.run("pytest tests/test_x.py")


def test_whitespace_differences_still_match(tmp_path):
    runner = make_runner(tmp_path, ["pytest -q"])
    assert runner.is_allowed("  pytest   -q ")


def test_shell_tricks_are_not_executed(tmp_path):
    runner = make_runner(tmp_path, ["pytest"])
    with pytest.raises(CommandNotAllowed):
        runner.run("pytest; rm -rf /")


def test_rejects_unparseable_command(tmp_path):
    runner = make_runner(tmp_path, ["pytest"])
    with pytest.raises(CommandNotAllowed, match="parse"):
        runner.run("pytest 'unclosed")


def test_missing_program_returns_error_result(tmp_path):
    runner = make_runner(tmp_path, ["definitely-not-a-real-program-xyz"])
    result = runner.run("definitely-not-a-real-program-xyz")
    assert result.exit_code is None
    assert "Could not start" in result.error


def test_timeout_kills_command(tmp_path):
    command = f"{PYTHON} -c \"print('start', flush=True); import time; time.sleep(30)\""
    result = make_runner(tmp_path, [command], timeout_seconds=1).run(command)
    assert result.timed_out
    assert result.exit_code is None
    assert "start" in result.stdout
    assert result.duration_seconds < 10


def test_api_keys_are_hidden_from_command(tmp_path, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-secret-1")
    monkeypatch.setenv("SOME_SERVICE_API_KEY", "sk-secret-2")
    monkeypatch.setenv("HARMLESS_VAR", "visible")
    command = f"{PYTHON} -c \"import os; print(dict(os.environ))\""
    result = make_runner(tmp_path, [command]).run(command)
    assert "sk-secret-1" not in result.stdout
    assert "sk-secret-2" not in result.stdout
    assert "visible" in result.stdout


def test_confirmed_command_becomes_runnable(tmp_path):
    command = f"{PYTHON} -c \"print('confirmed')\""
    runner = make_runner(tmp_path, ["pytest"])
    assert not runner.is_allowed(command)
    runner.add_confirmed_command(command)
    assert runner.run(command).stdout.strip() == "confirmed"
    assert not runner.is_allowed("rm -rf /")
