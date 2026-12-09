"""Execution log. Every event is one JSON line (the record of the run) plus a readable text view.

Files: logs/<timestamp>.jsonl and logs/<timestamp>.log in the agent's folder, never in the target repo.
Secrets are removed from every event before anything is written or printed.
"""

import json
import re
import sys
from dataclasses import asdict
from datetime import datetime
from pathlib import Path

from mini_agent.config import AGENT_ROOT

DEFAULT_LOGS_DIR = AGENT_ROOT / "logs"
REDACTED = "[REDACTED]"
MIN_SECRET_LENGTH = 8
MAX_SCREEN_LINES = 10
MAX_SUMMARY_ARG_CHARS = 80

# Key-like strings that may show up in test output even if they aren't ours.
SECRET_PATTERNS = [
    re.compile(r"AIza[0-9A-Za-z_\-]{30,}"),  # Google / Gemini
    re.compile(r"sk-[A-Za-z0-9_\-]{20,}"),  # Anthropic / OpenAI
    re.compile(r"ghp_[A-Za-z0-9]{30,}"),  # GitHub personal token
    re.compile(r"github_pat_[A-Za-z0-9_]{30,}"),
]


def redact_text(text, secrets):
    for secret in secrets:
        text = text.replace(secret, REDACTED)
    for pattern in SECRET_PATTERNS:
        text = pattern.sub(REDACTED, text)
    return text


def redact_value(value, secrets):
    """Redact every string inside nested dicts and lists."""
    if isinstance(value, str):
        return redact_text(value, secrets)
    if isinstance(value, dict):
        redacted = {}
        for key, item in value.items():
            redacted[key] = redact_value(item, secrets)
        return redacted
    if isinstance(value, (list, tuple)):
        redacted_items = []
        for item in value:
            redacted_items.append(redact_value(item, secrets))
        return redacted_items
    return value


def shorten_lines(text, max_lines):
    lines = text.splitlines()
    if len(lines) <= max_lines:
        return text
    hidden_count = len(lines) - max_lines
    return "\n".join(lines[:max_lines]) + f"\n... ({hidden_count} more lines in the log file)"


def short_arguments(arguments):
    """One-line hint of a tool call's target, for the summary line."""
    for key in ["path", "command", "pattern"]:
        if key in arguments:
            return str(arguments[key])[:MAX_SUMMARY_ARG_CHARS]
    return ""


def format_command_body(command_result):
    lines = [f"$ {command_result['command']}"]
    if command_result["error"]:
        lines.append(command_result["error"])
    elif command_result["timed_out"]:
        lines.append(f"TIMED OUT after {command_result['duration_seconds']:.1f}s")
    else:
        lines.append(f"exit code: {command_result['exit_code']} ({command_result['duration_seconds']:.1f}s)")
    if command_result["stdout"]:
        lines.append(command_result["stdout"].rstrip())
    if command_result["stderr"]:
        lines.append("--- stderr ---")
        lines.append(command_result["stderr"].rstrip())
    return "\n".join(lines)


class RunLog:
    def __init__(self, secrets, logs_dir=DEFAULT_LOGS_DIR, console=None):
        self.secrets = []
        for secret in secrets:
            if secret and len(secret) >= MIN_SECRET_LENGTH:
                self.secrets.append(secret)
        self.console = console or sys.stdout
        self.sequence = 0

        logs_dir = Path(logs_dir)
        logs_dir.mkdir(parents=True, exist_ok=True)
        base_name = datetime.now().strftime("%Y%m%d-%H%M%S")
        self.jsonl_path, self.text_path = unique_log_paths(logs_dir, base_name)
        self.jsonl_file = open(self.jsonl_path, "x", encoding="utf-8")
        self.text_file = open(self.text_path, "x", encoding="utf-8")

    def event(self, kind, phase, summary, body="", data=None):
        """Record one event. Returns the redacted record that was written."""
        self.sequence += 1
        record = {
            "seq": self.sequence,
            "time": datetime.now().isoformat(timespec="seconds"),
            "kind": kind,
            "phase": phase,
            "summary": summary,
            "body": body,
            "data": data or {},
        }
        record = redact_value(record, self.secrets)

        self.jsonl_file.write(json.dumps(record, ensure_ascii=False, default=str) + "\n")
        self.jsonl_file.flush()

        header = f"{record['time'][11:]} [{phase}] {kind}: {record['summary']}"
        self.write_text(header, record["body"])
        self.write_screen(header, record["body"])
        return record

    def redact(self, text):
        """Same redaction as the log, for files written next to it (report, patch)."""
        return redact_text(text, self.secrets)

    def info(self, phase, message):
        return self.event("info", phase, message)

    def model_reply(self, phase, response):
        tool_names = []
        tool_call_records = []
        for call in response.tool_calls:
            tool_names.append(call.name)
            tool_call_records.append(asdict(call))
        summary = f"stop={response.stop_reason}, tokens in/out={response.input_tokens}/{response.output_tokens}"
        if tool_names:
            summary += f", calls: {', '.join(tool_names)}"
        data = {
            "stop_reason": response.stop_reason,
            "input_tokens": response.input_tokens,
            "output_tokens": response.output_tokens,
            "tool_calls": tool_call_records,
        }
        return self.event("model", phase, summary, body=response.text, data=data)

    def tool_call(self, phase, call, result):
        if result.ok:
            status = "ok"
        else:
            status = "error"
        target = short_arguments(call.arguments)
        if target:
            summary = f"{call.name} {target} -> {status}"
        else:
            summary = f"{call.name} -> {status}"
        data = {
            "tool": call.name,
            "call_id": call.id,
            "arguments": call.arguments,
            "ok": result.ok,
            "truncated_for_model": result.truncated,
            "output_for_model": result.output,
        }
        body = result.output
        if result.command_result is not None:
            # Full evidence, even beyond what the model saw.
            data["command"] = asdict(result.command_result)
            body = format_command_body(data["command"])
        return self.event("tool", phase, summary, body=body, data=data)

    def write_text(self, header, body):
        self.text_file.write(header + "\n")
        if body:
            self.text_file.write(indent(body) + "\n")
        self.text_file.flush()

    def write_screen(self, header, body):
        print(header, file=self.console)
        if body:
            print(indent(shorten_lines(body, MAX_SCREEN_LINES)), file=self.console)

    def close(self):
        self.jsonl_file.close()
        self.text_file.close()


def indent(text):
    indented_lines = []
    for line in text.splitlines():
        indented_lines.append("    " + line)
    return "\n".join(indented_lines)


def unique_log_paths(logs_dir, base_name):
    """Two runs in the same second get -2, -3 ... instead of overwriting."""
    name = base_name
    counter = 2
    while (logs_dir / f"{name}.jsonl").exists() or (logs_dir / f"{name}.log").exists():
        name = f"{base_name}-{counter}"
        counter += 1
    return logs_dir / f"{name}.jsonl", logs_dir / f"{name}.log"
