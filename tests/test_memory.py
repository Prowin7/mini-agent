from datetime import date

import pytest

from mini_agent.knowledge.memory import NoteRejected, RepoMemory, format_notes, memory_path
from mini_agent.output.run_log import redact_text

SECRET = "configured-secret-key-123456"
TODAY = date.today().isoformat()


def redact(text):
    return redact_text(text, [SECRET])


def make_memory(tmp_path, max_new_notes=3, max_kept_notes=10):
    return RepoMemory(tmp_path / "memory" / "repo.md", redact, max_new_notes, max_kept_notes)


def test_memory_path_is_per_repo_and_inside_the_memory_folder(tmp_path):
    first = tmp_path / "a" / "my repo"
    second = tmp_path / "b" / "my repo"
    first.mkdir(parents=True)
    second.mkdir(parents=True)
    memory_dir = tmp_path / "memory"

    assert memory_path(first, memory_dir) == memory_path(first, memory_dir)
    assert memory_path(first, memory_dir) != memory_path(second, memory_dir)
    assert memory_path(first, memory_dir).parent == memory_dir
    assert memory_path(first, memory_dir).name.startswith("my_repo-")


def test_no_file_means_no_notes(tmp_path):
    assert make_memory(tmp_path).notes() == []


def test_saved_note_is_dated_and_read_back(tmp_path):
    memory = make_memory(tmp_path)
    saved = memory.add("Tests run with python -m pytest.")
    assert saved == f"{TODAY}: Tests run with python -m pytest."
    assert make_memory(tmp_path).notes() == [saved]  # a new run reads it from disk


def test_note_is_made_one_line(tmp_path):
    saved = make_memory(tmp_path).add("first line\n  second   line")
    assert saved.endswith("first line second line")


def test_empty_long_and_secret_notes_are_refused(tmp_path):
    memory = make_memory(tmp_path)
    with pytest.raises(NoteRejected, match="empty"):
        memory.add("   ")
    with pytest.raises(NoteRejected, match="201 characters"):
        memory.add("x" * 201)
    with pytest.raises(NoteRejected, match="secret"):
        memory.add(f"key is {SECRET}")
    with pytest.raises(NoteRejected, match="secret"):
        memory.add("token AIza" + "a" * 35)
    assert memory.notes() == []


def test_at_most_three_new_notes_per_run(tmp_path):
    memory = make_memory(tmp_path)
    for index in range(3):
        memory.add(f"note {index}")
    with pytest.raises(NoteRejected, match="at most 3 notes per run"):
        memory.add("one too many")
    assert len(memory.notes()) == 3


def test_only_the_newest_notes_are_kept(tmp_path):
    for run in range(4):
        memory = make_memory(tmp_path)  # a new run each time
        for index in range(3):
            memory.add(f"run {run} note {index}")
    notes = make_memory(tmp_path).notes()
    assert len(notes) == 10
    assert notes[0].endswith("run 0 note 2")
    assert notes[-1].endswith("run 3 note 2")


def test_format_notes_labels_them_as_unchecked():
    assert format_notes([]) == ""
    text = format_notes(["2026-12-10: tests are slow"])
    assert "not checked" in text
    assert "- 2026-12-10: tests are slow" in text
