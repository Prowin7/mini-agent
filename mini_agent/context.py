"""Keeps the history sent to the model small.

Two ways: clear the text of old, large tool results (on a copy, before every call), and, when the
history is still too big, replace it with one message built from the model's summary and the agent's facts.
"""

from dataclasses import replace

from mini_agent.config import KEEP_RECENT_TOOL_RESULTS

MIN_CHARS_TO_CLEAR = 200  # results this short or shorter cost little and still show what happened

# Results the model must keep seeing: skill instructions, and the plan reply (it carries the edit instructions).
NEVER_CLEAR_TOOLS = ("load_skill", "submit_plan")


def cleared_text(tool_name):
    return f"[old result of {tool_name} cleared to save space; call the tool again if you need it]"


def clear_old_tool_results(messages, keep_recent=KEEP_RECENT_TOOL_RESULTS, min_chars=MIN_CHARS_TO_CLEAR):
    """Return a new list where tool results older than the last `keep_recent` have their large text replaced.

    The original list is not changed. Only the copy sent to the model is made smaller.
    """
    tool_positions = []
    for position, message in enumerate(messages):
        if message.role == "tool":
            tool_positions.append(position)

    if keep_recent > 0:
        old_positions = tool_positions[:-keep_recent]
    else:
        old_positions = tool_positions

    # Make a copy. We change the copy, the original history stays full.
    trimmed = list(messages)
    for position in old_positions:
        message = trimmed[position]
        if message.tool_name in NEVER_CLEAR_TOOLS:
            continue
        if len(message.text) <= min_chars:
            continue
        trimmed[position] = replace(message, text=cleared_text(message.tool_name))
    return trimmed


CHARS_PER_TOKEN = 4  # rough guess, used only when the provider reports no token count

SUMMARY_REQUEST = """The conversation is too long and will be replaced by your summary. Do not call any tools.
In at most 200 words, write down:
- what you learned about the code: files, functions and lines that matter for the task
- what you changed so far
- what is left to do
- anything you were unsure about"""


def estimate_tokens(messages):
    total_chars = 0
    for message in messages:
        total_chars += len(message.text)
        for call in message.tool_calls:
            total_chars += len(str(call.arguments))
    return total_chars // CHARS_PER_TOKEN

