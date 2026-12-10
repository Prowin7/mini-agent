import subprocess

import pytest

from mini_agent.repo.workspace import Workspace, WorkspaceError, make_branch_name


def git_output(repo, *args):
    result = subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True, text=True)
    return result.stdout.strip()


def git(repo, *args):
    subprocess.run(
        ["git", "-c", "user.name=test", "-c", "user.email=test@example.com", *args],
        cwd=repo,
        check=True,
        capture_output=True,
    )


@pytest.fixture
def repo(tmp_path):
    repo_path = tmp_path / "repo"
    repo_path.mkdir()
    git(repo_path, "init")
    git(repo_path, "config", "user.name", "test")
    git(repo_path, "config", "user.email", "test@example.com")
    (repo_path / "app.py").write_text("print('hi')\n")
    (repo_path / ".gitignore").write_text("cache/\n")
    git(repo_path, "add", ".")
    git(repo_path, "commit", "-m", "initial")
    return repo_path


# --- resolve_path ---

def test_resolves_existing_file(repo):
    assert Workspace(repo).resolve_path("app.py") == (repo / "app.py").resolve()


def test_resolves_new_nested_file(repo):
    assert Workspace(repo).resolve_path("pkg/new.py") == (repo / "pkg" / "new.py").resolve()


def test_rejects_parent_escape(repo):
    with pytest.raises(WorkspaceError, match="outside"):
        Workspace(repo).resolve_path("../secret.txt")


def test_rejects_absolute_path_outside(repo):
    with pytest.raises(WorkspaceError, match="outside"):
        Workspace(repo).resolve_path("/etc/passwd")


def test_rejects_symlink_escape(repo, tmp_path):
    outside_file = tmp_path / "outside.txt"
    outside_file.write_text("x")
    (repo / "link.txt").symlink_to(outside_file)
    with pytest.raises(WorkspaceError, match="outside"):
        Workspace(repo).resolve_path("link.txt")


def test_rejects_git_dir(repo):
    with pytest.raises(WorkspaceError, match=".git"):
        Workspace(repo).resolve_path(".git/config")


def test_rejects_env_files(repo):
    for name in [".env", ".env.local", "sub/.env"]:
        with pytest.raises(WorkspaceError, match="secret"):
            Workspace(repo).resolve_path(name)


def test_allows_files_with_env_in_name(repo):
    Workspace(repo).resolve_path("env.py")


def test_rejects_empty_path(repo):
    with pytest.raises(WorkspaceError, match="empty"):
        Workspace(repo).resolve_path("  ")


# --- require_clean_tree ---

def test_clean_repo_returns_snapshot(repo):
    snapshot = Workspace(repo).require_clean_tree()
    assert snapshot.branch
    assert len(snapshot.head_commit) == 40


def test_modified_file_is_refused(repo):
    (repo / "app.py").write_text("changed\n")
    with pytest.raises(WorkspaceError, match="app.py"):
        Workspace(repo).require_clean_tree()


def test_untracked_file_is_refused(repo):
    (repo / "new.py").write_text("x\n")
    with pytest.raises(WorkspaceError, match="new.py"):
        Workspace(repo).require_clean_tree()


def test_ignored_files_do_not_count(repo):
    (repo / "cache").mkdir()
    (repo / "cache" / "data.bin").write_text("x")
    Workspace(repo).require_clean_tree()


def test_many_dirty_files_are_truncated(repo):
    for number in range(15):
        (repo / f"file{number}.txt").write_text("x")
    with pytest.raises(WorkspaceError, match="and 5 more"):
        Workspace(repo).require_clean_tree()


def test_subdirectory_is_refused(repo):
    (repo / "pkg").mkdir()
    with pytest.raises(WorkspaceError, match="not the repository root"):
        Workspace(repo / "pkg").require_clean_tree()


def test_repo_without_commits_is_refused(tmp_path):
    git(tmp_path, "init")
    with pytest.raises(WorkspaceError, match="no commits"):
        Workspace(tmp_path).require_clean_tree()


def test_not_a_git_repo_is_refused(tmp_path):
    with pytest.raises(WorkspaceError, match="failed"):
        Workspace(tmp_path).require_clean_tree()


# --- agent branch ---

def test_branch_name_from_task():
    assert make_branch_name("Fix the divide-by-zero bug!") == "agent/fix-the-divide-by-zero-bug"


def test_branch_name_keeps_first_six_words():
    assert make_branch_name("one two three four five six seven") == "agent/one-two-three-four-five-six"


def test_branch_name_fallback_when_no_letters():
    assert make_branch_name("???") == "agent/task"


def test_creates_and_switches_to_agent_branch(repo):
    workspace = Workspace(repo)
    snapshot = workspace.require_clean_tree()
    branch = workspace.create_agent_branch("Fix divide bug")
    assert branch == "agent/fix-divide-bug"
    assert git_output(repo, "rev-parse", "--abbrev-ref", "HEAD") == branch
    assert git_output(repo, "rev-parse", "HEAD") == snapshot.head_commit


def test_existing_branch_is_refused(repo):
    git(repo, "branch", "agent/fix-divide-bug")
    with pytest.raises(WorkspaceError, match="already exists"):
        Workspace(repo).create_agent_branch("Fix divide bug")
    assert git_output(repo, "rev-parse", "--abbrev-ref", "HEAD") != "agent/fix-divide-bug"


def test_commit_all_commits_on_agent_branch_only(repo):
    workspace = Workspace(repo)
    base = workspace.require_clean_tree()
    workspace.create_agent_branch("Fix divide bug")
    (repo / "app.py").write_text("changed\n")
    (repo / "new.py").write_text("x\n")

    commit = workspace.commit_all("fix: divide bug")

    assert commit == git_output(repo, "rev-parse", "agent/fix-divide-bug")
    assert git_output(repo, "rev-parse", base.branch) == base.head_commit
    assert git_output(repo, "status", "--porcelain") == ""


def test_commit_all_with_no_changes_returns_none(repo):
    workspace = Workspace(repo)
    workspace.create_agent_branch("Fix divide bug")
    assert workspace.commit_all("nothing") is None


def test_commit_refused_without_agent_branch(repo):
    with pytest.raises(WorkspaceError, match="No agent branch"):
        Workspace(repo).commit_all("x")


def test_commit_refused_if_branch_changed(repo):
    workspace = Workspace(repo)
    base = workspace.require_clean_tree()
    workspace.create_agent_branch("Fix divide bug")
    git(repo, "switch", base.branch)
    (repo / "app.py").write_text("changed\n")
    with pytest.raises(WorkspaceError, match="refusing to commit"):
        workspace.commit_all("x")
    assert git_output(repo, "rev-parse", base.branch) == base.head_commit


# --- changed_files / diff ---

def test_changed_files_and_diff_since_start(repo):
    workspace = Workspace(repo)
    start = git_output(repo, "rev-parse", "HEAD")
    workspace.create_agent_branch("change things")
    (repo / "app.py").write_text("print('bye')\n")
    (repo / "new.py").write_text("x = 1\n")
    git(repo, "mv", ".gitignore", "ignore.txt")
    workspace.commit_all("agent change")

    changes = workspace.changed_files(start)
    assert ("M", "app.py") in changes
    assert ("A", "new.py") in changes
    assert ("R", "ignore.txt") in changes
    diff_text = workspace.diff(start)
    assert "+print('bye')" in diff_text
    assert diff_text.endswith("\n")


def test_diff_is_a_patch_that_applies(repo, tmp_path):
    # A blank context line at the end of a hunk is a single space; trimming it corrupts the patch.
    (repo / "app.py").write_text("a = 1\n\n\n\nb = 2\n")
    git(repo, "commit", "-am", "more lines")
    workspace = Workspace(repo)
    start = git_output(repo, "rev-parse", "HEAD")
    workspace.create_agent_branch("edit middle")
    (repo / "app.py").write_text("a = 10\n\n\n\nb = 2\n")
    workspace.commit_all("agent change")

    patch_path = tmp_path / "change.patch"
    patch_path.write_text(workspace.diff(start))
    subprocess.run(["git", "apply", "--check", "-R", str(patch_path)], cwd=repo, check=True, capture_output=True)


def test_no_changes_gives_empty_diff(repo):
    workspace = Workspace(repo)
    start = git_output(repo, "rev-parse", "HEAD")
    assert workspace.changed_files(start) == []
    assert workspace.diff(start) == ""


# --- delete_empty_agent_branch ---

def test_deletes_empty_branch_and_goes_back(repo):
    workspace = Workspace(repo)
    snapshot = workspace.require_clean_tree()
    workspace.create_agent_branch("do nothing")
    assert workspace.delete_empty_agent_branch(snapshot) == "agent/do-nothing"
    assert git_output(repo, "rev-parse", "--abbrev-ref", "HEAD") == snapshot.branch
    assert git_output(repo, "branch", "--list", "agent/*") == ""


def test_keeps_branch_with_commits(repo):
    workspace = Workspace(repo)
    snapshot = workspace.require_clean_tree()
    workspace.create_agent_branch("real work")
    (repo / "app.py").write_text("print('changed')\n")
    workspace.commit_all("agent change")
    with pytest.raises(WorkspaceError, match="has commits"):
        workspace.delete_empty_agent_branch(snapshot)
    assert git_output(repo, "rev-parse", "--abbrev-ref", "HEAD") == "agent/real-work"


def test_keeps_branch_with_uncommitted_changes(repo):
    workspace = Workspace(repo)
    snapshot = workspace.require_clean_tree()
    workspace.create_agent_branch("half done")
    (repo / "app.py").write_text("print('changed')\n")
    with pytest.raises(WorkspaceError, match="uncommitted"):
        workspace.delete_empty_agent_branch(snapshot)
    assert (repo / "app.py").read_text() == "print('changed')\n"


def test_detached_start_goes_back_to_the_same_commit(repo):
    start = git_output(repo, "rev-parse", "HEAD")
    git(repo, "switch", "--detach", start)
    workspace = Workspace(repo)
    snapshot = workspace.require_clean_tree()
    workspace.create_agent_branch("detached run")
    workspace.delete_empty_agent_branch(snapshot)
    assert git_output(repo, "rev-parse", "HEAD") == start
    assert git_output(repo, "branch", "--list", "agent/*") == ""
