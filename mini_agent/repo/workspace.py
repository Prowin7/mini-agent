"""Safety boundary: keeps every file access inside the target repo and manages git state.

Git rules: start only from a clean tree, do all work on a new agent/<task-slug> branch,
never switch back to the starting branch, commit only on the agent branch.
"""

import re
import subprocess
from pathlib import Path

from mini_agent.models import GitSnapshot

BLOCKED_DIR_NAME = ".git"
GIT_TIMEOUT_SECONDS = 30
MAX_DIRTY_FILES_SHOWN = 10
AGENT_BRANCH_PREFIX = "agent/"
MAX_SLUG_WORDS = 6
MAX_SLUG_LENGTH = 50
FALLBACK_SLUG = "task"
DETACHED_HEAD = "(detached)"  # how git status --porcelain=v2 names a detached HEAD


class WorkspaceError(Exception):
    """Raised when a path or the repository state is not allowed."""


def is_secret_file(name):
    return name == ".env" or name.startswith(".env.")


def make_branch_name(task):
    """Turn a task into agent/<slug>, e.g. 'Fix the divide bug!' -> 'agent/fix-the-divide-bug'."""
    words = re.findall(r"[a-z0-9]+", task.lower())
    slug = "-".join(words[:MAX_SLUG_WORDS])[:MAX_SLUG_LENGTH].strip("-")
    if not slug:
        slug = FALLBACK_SLUG
    return AGENT_BRANCH_PREFIX + slug


class Workspace:
    def __init__(self, root):
        self.root = Path(root).resolve()
        self.agent_branch = None

    def resolve_path(self, relative_path):
        """Return the absolute path inside the repo, or raise WorkspaceError.

        Follows symlinks before checking, so a link pointing outside the repo is rejected.
        """
        if not str(relative_path).strip():
            raise WorkspaceError("Path must not be empty.")

        candidate = (self.root / relative_path).resolve()
        if not candidate.is_relative_to(self.root):
            raise WorkspaceError(f"Path is outside the repository: {relative_path}")

        for part in candidate.relative_to(self.root).parts:
            if part == BLOCKED_DIR_NAME:
                raise WorkspaceError(f"Access to {BLOCKED_DIR_NAME}/ is not allowed: {relative_path}")

        if is_secret_file(candidate.name):
            raise WorkspaceError(f"Access to secret files is not allowed: {relative_path}")

        return candidate

    def relative(self, absolute_path):
        """Repo-relative path as a string, for logs and messages."""
        return str(Path(absolute_path).relative_to(self.root))

    def require_clean_tree(self):
        """Refuse to continue unless the repo root has commits and no uncommitted or untracked changes.

        Ignored files (per .gitignore) do not count. The agent never stashes anything.
        """
        top_level = Path(self.run_git(["rev-parse", "--show-toplevel"])).resolve()
        if top_level != self.root:
            raise WorkspaceError(f"Path is not the repository root. Use: {top_level}")

        # One call gives branch, HEAD commit and changed files.
        # Header lines start with "# branch."; every other line is a changed file.
        status_output = self.run_git(["status", "--porcelain=v2", "--branch"])
        head_commit = ""
        branch = ""
        dirty_paths = []
        for line in status_output.splitlines():
            if line.startswith("# branch.oid "):
                head_commit = line.removeprefix("# branch.oid ")
            elif line.startswith("# branch.head "):
                branch = line.removeprefix("# branch.head ")
            elif not line.startswith("#"):
                dirty_paths.append(path_from_status_line(line))

        if head_commit == "(initial)":
            raise WorkspaceError("Repository has no commits yet. Make an initial commit first.")
        if dirty_paths:
            raise WorkspaceError(build_dirty_message(dirty_paths))
        return GitSnapshot(branch=branch, head_commit=head_commit)

    def list_repo_files(self):
        """Repo-relative paths of tracked and untracked files, skipping gitignored and secret files."""
        output = self.run_git(["ls-files", "--cached", "--others", "--exclude-standard", "-z"])
        files = []
        for relative_path in output.split("\0"):
            if not relative_path:
                continue
            if is_secret_file(Path(relative_path).name):
                continue
            if not (self.root / relative_path).is_file():
                continue  # deleted files and submodule folders
            files.append(relative_path)
        return sorted(files)

    def create_agent_branch(self, task):
        """Create and switch to agent/<slug> from the current branch. Refuse if it already exists.

        Call only after require_clean_tree(). The only switch back is delete_empty_agent_branch().
        """
        branch_name = make_branch_name(task)
        if self.run_git(["branch", "--list", branch_name]):
            raise WorkspaceError(
                f"Branch {branch_name} already exists. Delete or rename it, then run again."
            )
        self.run_git(["switch", "-c", branch_name])
        self.agent_branch = branch_name
        return branch_name

    def commit_all(self, message):
        """Stage everything and make one commit on the agent branch.

        Returns the new commit hash, or None if there was nothing to commit.
        Refuses unless the repo is still on the agent branch this run created.
        """
        if self.agent_branch is None:
            raise WorkspaceError("No agent branch was created; refusing to commit.")
        current_branch = self.run_git(["rev-parse", "--abbrev-ref", "HEAD"])
        if current_branch != self.agent_branch:
            raise WorkspaceError(
                f"Expected to be on {self.agent_branch} but on {current_branch}; refusing to commit."
            )
        if not self.run_git(["status", "--porcelain"]):
            return None
        self.run_git(["add", "--all"])
        self.run_git(["commit", "-m", message])
        return self.run_git(["rev-parse", "HEAD"])

    def delete_empty_agent_branch(self, snapshot):
        """Go back to where the run started and delete the agent branch, only if it holds no work.

        Refuses if the branch has commits or uncommitted changes. Used when a run changed nothing.
        """
        if self.agent_branch is None:
            raise WorkspaceError("No agent branch was created; nothing to delete.")
        current_branch = self.run_git(["rev-parse", "--abbrev-ref", "HEAD"])
        if current_branch != self.agent_branch:
            raise WorkspaceError(f"Expected to be on {self.agent_branch} but on {current_branch}; not deleting.")
        if self.run_git(["status", "--porcelain"]):
            raise WorkspaceError(f"{self.agent_branch} has uncommitted changes; not deleting.")
        if self.run_git(["rev-parse", "HEAD"]) != snapshot.head_commit:
            raise WorkspaceError(f"{self.agent_branch} has commits; not deleting.")

        if snapshot.branch == DETACHED_HEAD:
            self.run_git(["switch", "--detach", snapshot.head_commit])
        else:
            self.run_git(["switch", snapshot.branch])
        self.run_git(["branch", "-d", self.agent_branch])  # -d refuses to drop unmerged work
        deleted_branch = self.agent_branch
        self.agent_branch = None
        return deleted_branch

    def changed_files(self, base_commit):
        """(status letter, path) for each file that differs between base_commit and HEAD."""
        output = self.run_git(["diff", "--name-status", base_commit, "HEAD"])
        changes = []
        for line in output.splitlines():
            parts = line.split("\t")
            # Renames look like "R100<TAB>old<TAB>new"; keep the new path.
            changes.append((parts[0][0], parts[-1]))
        return changes

    def diff(self, base_commit):
        """Full diff from base_commit to HEAD, exactly as git prints it, so it applies as a patch."""
        return self.run_git(["diff", base_commit, "HEAD"], strip=False)

    def run_git(self, args, strip=True):
        """Run one git command in the repo and return stdout (trimmed unless strip=False).

        Callers pass fixed commands only. Patches must not be trimmed: a trailing space is part of a diff line.
        """
        try:
            result = subprocess.run(
                ["git", *args],
                cwd=self.root,
                capture_output=True,
                text=True,
                timeout=GIT_TIMEOUT_SECONDS,
            )
        except FileNotFoundError:
            raise WorkspaceError("git is not installed or not on PATH.")
        except subprocess.TimeoutExpired:
            raise WorkspaceError(f"git {' '.join(args)} timed out.")

        if result.returncode != 0:
            raise WorkspaceError(f"git {' '.join(args)} failed: {result.stderr.strip()}")
        if strip:
            return result.stdout.strip()
        return result.stdout


def path_from_status_line(line):
    """Extract the file path from one `git status --porcelain=v2` entry line.

    Entry kinds: "1" changed, "2" renamed/copied, "u" unmerged, "?" untracked.
    The path is the last field; the number of fields before it depends on the kind.
    """
    kind = line[0]
    if kind == "1":
        return line.split(" ", 8)[8]
    if kind == "2":
        return line.split(" ", 9)[9].split("\t")[0]
    if kind == "u":
        return line.split(" ", 10)[10]
    return line[2:]


def build_dirty_message(dirty_paths):
    shown_paths = dirty_paths[:MAX_DIRTY_FILES_SHOWN]
    message_lines = ["Repository has uncommitted or untracked changes:"]
    for path in shown_paths:
        message_lines.append(f"  {path}")
    hidden_count = len(dirty_paths) - len(shown_paths)
    if hidden_count > 0:
        message_lines.append(f"  ... and {hidden_count} more")
    message_lines.append("Commit or stash them first. The agent never stashes your work.")
    return "\n".join(message_lines)
