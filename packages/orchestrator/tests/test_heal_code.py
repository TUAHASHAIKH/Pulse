"""Finding the code that crashed, and putting a fix on a branch, in a real git repository."""

import subprocess

import pytest

from app.heal.git_code import HealError, create_branch, release_code, what_changed
from app.heal.locate import locate

PATCH = """--- a/src/cart.js
+++ b/src/cart.js
@@ -1,3 +1,3 @@
 function total(items) {
-  return items.length;
+  return (items || []).length;
 }
"""
BROKEN = "function total(items) {\n  return items.length;\n}\n"


def git(repo, *args):
    return subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True, text=True).stdout.strip()


@pytest.fixture
def repo(tmp_path):
    folder = tmp_path / "shop"
    (folder / "src").mkdir(parents=True)
    git(folder, "init", "-q", "-b", "main")
    for key, value in {"user.name": "T", "user.email": "t@example.invalid", "core.autocrlf": "false", "commit.gpgsign": "false"}.items():
        git(folder, "config", key, value)
    file = folder / "src" / "cart.js"

    def commit(text, message):
        file.write_bytes(text.encode())
        git(folder, "add", ".")
        git(folder, "commit", "-qm", message)
        return git(folder, "rev-parse", "HEAD")

    shas = [commit("// v1\n", "first"), commit(BROKEN, "count the items"), commit("// v3\n", "third")]
    return folder, shas


def test_the_code_is_the_one_that_crashed_not_the_current_one(repo):
    folder, (first, crashed, _) = repo
    with release_code(folder, crashed[:12]) as code:
        assert (code.folder / "src/cart.js").read_text() == BROKEN
        assert (code.commit, code.subject, code.assumed) == (crashed, "count the items", False)
        assert "+  return items.length;" in what_changed(code, first)
        assert "+  return items.length;" in what_changed(code, None)
        copy = code.folder
    assert not copy.exists()


def test_without_a_commit_the_current_code_is_used_and_said_so(repo):
    folder, shas = repo
    with release_code(folder, None) as code:
        assert code.assumed and code.commit == shas[-1]


@pytest.mark.parametrize("commit,why", [("a" * 40, "not in"), ("--output=x", "not a commit id"), ("HEAD", "not a commit id")])
def test_unknown_commits(repo, commit, why):
    with pytest.raises(HealError, match=why):
        with release_code(repo[0], commit):
            pass


def test_a_folder_without_git(tmp_path, monkeypatch):
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path.parent))
    with pytest.raises(HealError, match="not a git repository"):
        with release_code(tmp_path, None):
            pass


@pytest.mark.parametrize("patch", [PATCH, PATCH.replace("@@ -1,3 +1,3 @@", "@@ -40,3 +40,3 @@")])
def test_the_fix_goes_to_a_new_branch_and_nothing_else_moves(repo, patch):
    folder, (_, crashed, last) = repo
    (folder / "src/cart.js").write_text("my unsaved work")
    (folder / "staged.txt").write_text("x")
    git(folder, "add", "staged.txt")
    before = git(folder, "status", "--porcelain")
    with release_code(folder, crashed) as code:
        first = create_branch(code, "pulse/fix-1", patch, "fix: x")
        second = create_branch(code, "pulse/fix-1", PATCH, "fix: x")
    assert (first, second) == ("pulse/fix-1", "pulse/fix-1-2")
    assert "(items || []).length" in git(folder, "show", "pulse/fix-1:src/cart.js")
    assert git(folder, "rev-parse", "pulse/fix-1^") == crashed
    assert git(folder, "rev-parse", "HEAD") == last and git(folder, "branch", "--show-current") == "main"
    assert git(folder, "status", "--porcelain") == before


def test_a_patch_for_other_code_is_refused(repo):
    folder, (first, _, _) = repo
    with release_code(folder, first) as code, pytest.raises(HealError, match="does not fit"):
        create_branch(code, "pulse/fix-1", PATCH, "x")
    assert git(folder, "branch", "--list", "pulse/*") == ""


def files(folder, *paths):
    for path in paths:
        (folder / path).parent.mkdir(parents=True, exist_ok=True)
        (folder / path).write_text(f"// {path}\n  second line\n")


def test_locate(tmp_path):
    files(tmp_path, "todos.js", "faults/a/todos.js", "node_modules/x/todos.js")
    assert locate(tmp_path, "/app/todos.js", 2) == ("todos.js", "second line")
    files(tmp_path, "api/src/cart.js", "web/src/cart.js")
    assert locate(tmp_path, "/srv/web/src/cart.js", 1)[0] == "web/src/cart.js"
    with pytest.raises(HealError, match="could be any"):
        locate(tmp_path, "/app/src/cart.js", 1)
    with pytest.raises(HealError, match="not in the repository"):
        locate(tmp_path, "/app/dist/bundle.js", 1)
    with pytest.raises(HealError, match="only 2 lines"):
        locate(tmp_path, "/app/todos.js", 9)
