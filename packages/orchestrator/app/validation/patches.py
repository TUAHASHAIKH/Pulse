"""
Unified diffs as an AI writes them: read them, fit them to the real files, apply them.

In such a patch the line numbers, counts, line endings and spaces at line ends
are often a little off. `fit` finds the place by the code itself and writes the
patch again so that git applies it exactly. The sandbox then tests the same
change that later lands in the project, and no other byte of a file changes.
"""

from __future__ import annotations

import difflib
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

_NUMBERS = re.compile(r"^@@ -(\d+)(?:,\d+)? \+\d+(?:,\d+)? @@")
_GIT_HEADER = re.compile(
    r"^(?:diff --git |index [0-9a-f]+\.\.[0-9a-f]+|(?:new|deleted) file mode \d|(?:old|new) mode \d|similarity index |rename (?:from|to) )"
)


class DoesNotFit(ValueError):
    """The files are not the ones the patch was written for."""


@dataclass
class Hunk:
    start: int                   # where it begins in the file before, as the patch says
    lines: list[tuple[str, str]]  # (" ", "-" or "+", the text)

    @property
    def old(self) -> list[str]:
        return [text for sign, text in self.lines if sign != "+"]

    @property
    def new(self) -> list[str]:
        return [text for sign, text in self.lines if sign != "-"]


@dataclass
class Change:
    path: str
    new_file: bool = False
    hunks: list[Hunk] = field(default_factory=list)


@dataclass
class Fitted:
    patch: str               # exact for the files as they are, with their line endings
    contents: dict[str, bytes]  # what each changed file will hold


def parse(patch: str) -> list[Change]:
    """The changes per file. Forgives code fences, missing counts and lost leading spaces."""
    lines = patch.replace("\r\n", "\n").split("\n")
    changes: dict[str, Change] = {}
    change: Optional[Change] = None
    hunk: Optional[Hunk] = None
    for i, line in enumerate(lines):
        # a removed SQL comment also starts with "--- ": a real header is followed by "+++ "
        if line.startswith("--- ") and (hunk is None or lines[i + 1:i + 2] and lines[i + 1].startswith("+++ ")):
            hunk = None
        elif line.startswith("+++ ") and (hunk is None or lines[i - 1].startswith("--- ")):
            path = re.sub(r"^[ab]/", "", line[4:].split("\t")[0].strip())
            change = changes.setdefault(path, Change(path, new_file=i > 0 and lines[i - 1].startswith("--- /dev/null")))
            hunk = None
        elif change is None:
            continue
        elif line.startswith("@@"):
            numbers = _NUMBERS.match(line)
            hunk = Hunk(int(numbers[1]) if numbers else 1, [])
            change.hunks.append(hunk)
        elif _GIT_HEADER.match(line):
            hunk = None
        elif hunk is None or line.startswith(("```", "\\")):
            continue
        elif line[:1] in ("+", "-", " "):
            hunk.lines.append((line[0], line[1:]))
        else:  # an empty line, or one that lost its leading space
            hunk.lines.append((" ", line))
    for change in changes.values():
        for hunk in change.hunks:  # empty lines at the end belong to the patch text, not to the file
            while hunk.lines and hunk.lines[-1][0] == " " and not hunk.lines[-1][1].strip():
                hunk.lines.pop()
        change.hunks = [h for h in change.hunks if h.lines]
    return [c for c in changes.values() if c.hunks]


def clean(patch: str) -> str:
    """The patch in the form git reads, with counts that match its lines."""
    return write(parse(patch))


def write(changes: list[Change]) -> str:
    out: list[str] = []
    for change in changes:
        out += ["--- /dev/null" if change.new_file else f"--- a/{change.path}", f"+++ b/{change.path}"]
        shift = 0
        for hunk in change.hunks:
            old, new = len(hunk.old), len(hunk.new)
            out.append(f"@@ -{hunk.start},{old} +{max(1, hunk.start + shift)},{new} @@")
            out += [sign + text for sign, text in hunk.lines]
            shift += new - old
    return "\n".join(out) + "\n" if out else ""


def _find(lines: list[str], block: list[str]) -> list[int]:
    """Where `block` stands in the file. Whole lines only: "line 2" is not in "line 20"."""
    want = [text.rstrip() for text in block]
    have = [text.rstrip() for text in lines]
    return [i for i in range(len(have) - len(want) + 1) if have[i:i + len(want)] == want] if want else []


def _only(places: list[int], expected: int) -> Optional[int]:
    """The one place, or the one the patch names when the code occurs more than once."""
    if len(places) == 1:
        return places[0]
    return expected if expected in places else None


def apply_to_text(content: str, hunks: list[Hunk]) -> str:
    """The new content. Lines the patch doesn't change keep every character they have."""
    closed = content.endswith("\n") or not content
    lines = content.split("\n")
    if closed:
        lines.pop()
    elif len(lines) > 1 and lines[-2].endswith("\r"):
        lines[-1] += "\r"  # as if the last line were ended like the others; undone below
    shift = 0
    for hunk in hunks:
        old, changes = hunk.old, hunk.lines
        expected = hunk.start - 1 + shift
        if not lines and not old:
            at: Optional[int] = 0  # a new or empty file
        else:
            at = _only(_find(lines, old), expected)
        if at is None:  # the lines around it differ: the removed lines alone may be enough
            changes = [c for c in hunk.lines if c[0] != " "]
            old = [text for sign, text in changes if sign == "-"]
            at = _only(_find(lines, old), expected)
            changes.sort(key=lambda c: c[0] == "+")
        if at is None:
            raise DoesNotFit("Could not locate unique matching code block" if old else "Context mismatch for additions-only hunk")
        block = lines[at:at + len(old)]
        near = block or lines[max(0, at - 1):at + 1]
        ending = "\r" if near and near[0].endswith("\r") else ""
        rest = iter(block)
        new: list[str] = []
        for sign, text in changes:
            if sign == "+":
                new.append(text + ending)
            else:
                kept = next(rest)
                if sign == " ":
                    new.append(kept)
        lines[at:at + len(old)] = new
        shift += len(new) - len(old)
    text = "\n".join(lines)
    return text + "\n" if closed and lines else text.removesuffix("\r")


def is_in_text(content: str, hunks: list[Hunk]) -> bool:
    """True when the content already has the new code, and no longer the old code."""
    lines = content.split("\n")
    shift = 0
    for hunk in hunks:
        places = _find(lines, hunk.new)
        here = hunk.start - 1 + shift in places
        shift += len(hunk.new) - len(hunk.old)
        if here:
            continue
        added = [text for sign, text in hunk.lines if sign == "+"]
        removed = [text for sign, text in hunk.lines if sign == "-"]
        if removed and _find(lines, hunk.old):
            return False
        # the lines around it may have changed since
        if not places and not (added and removed and _find(lines, added) and not _find(lines, removed)):
            return False
    return True


def _diff(change: Change, before: str, after: str) -> str:
    def split(text: str) -> list[str]:  # splitlines() would also split at a form feed
        return re.findall(r"[^\n]*\n|[^\n]+", text)

    tab = "\t" if " " in change.path else ""  # how git ends a name with spaces
    source = "/dev/null" if change.new_file else f"a/{change.path}{tab}"
    lines = difflib.unified_diff(split(before), split(after), source, f"b/{change.path}{tab}")
    return "".join(l if l.endswith("\n") else l + "\n\\ No newline at end of file\n" for l in lines)


def inside(root: Path, path: str) -> Optional[Path]:
    """The file in the project, or None if the path leads out of it or into .git or .pulse."""
    target = (root / path).resolve()
    try:
        parts = target.relative_to(root.resolve()).parts
    except ValueError:
        return None
    return None if not parts or parts[0] in (".git", ".pulse") else target


def fit(patch: str, root: Path) -> Fitted:
    """The patch for the files as they are now. Raises DoesNotFit, and never writes anything."""
    changes = parse(patch)
    if not changes:
        raise DoesNotFit("Could not parse filenames from patch")
    result = Fitted("", {})
    for change in changes:
        target = inside(root, change.path)
        if target is None:
            raise DoesNotFit(f"The path is outside the project: {change.path}")
        if not target.is_file() and not (change.new_file and not target.exists()):
            raise DoesNotFit(f"Target file not found: {change.path}")
        # surrogateescape: bytes that are not UTF-8 come back out as they went in
        before = target.read_bytes().decode("utf-8", errors="surrogateescape") if target.is_file() else ""
        try:
            after = apply_to_text(before, change.hunks)
        except DoesNotFit as e:
            raise DoesNotFit(f"{e} in {change.path}") from None
        if after != before:
            result.patch += _diff(change, before, after)
            result.contents[change.path] = after.encode("utf-8", errors="surrogateescape")
    if not result.contents:
        raise DoesNotFit("No changes applied (content already up to date or patch empty)")
    return result


def exact(patch: str, root: Path) -> str:
    """The patch for the files as they are, line endings included, or as it is when it doesn't fit."""
    try:
        return fit(patch, root).patch
    except DoesNotFit:
        return patch


def is_applied(patch: str, root: Path) -> bool:
    """True when every change of the patch is already in the files."""
    changes = parse(patch)
    for change in changes:
        target = inside(root, change.path)
        if target is None or not target.is_file():
            return False
        if not is_in_text(target.read_bytes().decode("utf-8", errors="surrogateescape"), change.hunks):
            return False
    return bool(changes)
