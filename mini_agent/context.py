"""Keeps the history sent to the model small by clearing the text of old, large tool results.

Works on a copy: the caller's message list is never changed, so logs and debugging keep everything.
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
