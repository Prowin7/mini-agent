"""Short notes the agent saves about a repo, shown at the start of the next run on the same repo.

Notes live in the agent's own memory/ folder (gitignored), one file per repo, never inside the repo.
The model writes them from what it read, so they are shown as unchecked and kept short.
"""

import hashlib
import re
from datetime import date

from mini_agent.config import AGENT_ROOT

DEFAULT_MEMORY_DIR = AGENT_ROOT / "memory"
MAX_NOTE_CHARS = 200
NOTE_PREFIX = "- "


class NoteRejected(Exception):
    """The note was not saved; the message tells the model why."""


def memory_path(repo_root, memory_dir=DEFAULT_MEMORY_DIR):
    """One file per repo: readable folder name plus a hash of the full path, so same-named repos don't mix."""
    full_path = str(repo_root.resolve())
    path_hash = hashlib.sha256(full_path.encode("utf-8")).hexdigest()[:12]
    folder_name = re.sub(r"[^A-Za-z0-9_-]", "_", repo_root.resolve().name)
    return memory_dir / f"{folder_name}-{path_hash}.md"


class RepoMemory:
    def __init__(self, path, redact, max_new_notes, max_kept_notes):
        """redact: function that removes secrets from text (RunLog.redact)."""
        self.path = path
        self.redact = redact
        self.max_new_notes = max_new_notes
        self.max_kept_notes = max_kept_notes
        self.new_notes_count = 0

    def notes(self):
        """Saved notes, oldest first."""
        if not self.path.is_file():
            return []
        notes = []
        for line in self.path.read_text(encoding="utf-8").splitlines():
            if line.startswith(NOTE_PREFIX):
                notes.append(line[len(NOTE_PREFIX):])
        return notes

    def add(self, text):
        """Save one note right away. Raises NoteRejected. Returns the saved line."""
        note = " ".join(text.split())  # one line
        if not note:
            raise NoteRejected("The note is empty.")
        if len(note) > MAX_NOTE_CHARS:
            raise NoteRejected(f"The note has {len(note)} characters; the limit is {MAX_NOTE_CHARS}.")
        if self.redact(note) != note:
            raise NoteRejected("The note looks like it contains a secret. Notes must never hold secrets.")
        if self.new_notes_count >= self.max_new_notes:
            raise NoteRejected(f"Note limit reached: at most {self.max_new_notes} notes per run.")

        saved_line = f"{date.today().isoformat()}: {note}"
        notes = self.notes()
        notes.append(saved_line)
        notes = notes[-self.max_kept_notes:]
        self.write(notes)
        self.new_notes_count += 1
        return saved_line

    def write(self, notes):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        lines = ["# mini-agent notes (newest last)"]
        for note in notes:
            lines.append(NOTE_PREFIX + note)
        self.path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def format_notes(notes):
    """Text showing the notes to the model, or "" when there are none."""
    if not notes:
        return ""
    lines = ["Notes saved about this repo by mini-agent runs (may be outdated and were not checked; the code wins):"]
    for note in notes:
        lines.append(NOTE_PREFIX + note)
    return "\n".join(lines)
