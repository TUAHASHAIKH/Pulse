"""
Parse unified diffs into structured hunks with line-number mapping.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Callable, Optional

# Written by tools, not by people. Whole names: src/yarn.lock.parser.ts is code.
NOISE_NAMES = frozenset({
    ".gitignore", ".antigravityignore", ".gitattributes",
    "package-lock.json", "npm-shrinkwrap.json", "yarn.lock", "pnpm-lock.yaml", "bun.lock", "bun.lockb",
    "poetry.lock", "uv.lock", "pdm.lock", "pipfile.lock",
    "cargo.lock", "composer.lock", "gemfile.lock", "go.sum",
})

HUNK_HEADER = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")
_ESCAPES = {"a": 7, "b": 8, "t": 9, "n": 10, "v": 11, "f": 12, "r": 13}


@dataclass
class DiffHunk:
    file: str
    old_start: int
    new_start: int
    new_line_count: int
    lines: list[str] = field(default_factory=list)

    def new_line_range(self) -> tuple[int, int]:
        if self.new_line_count <= 0:
            end = self.new_start
        else:
            end = self.new_start + self.new_line_count - 1
        return self.new_start, max(self.new_start, end)


@dataclass
class ParsedDiff:
    files: list[str] = field(default_factory=list)
    hunks_by_file: dict[str, list[DiffHunk]] = field(default_factory=dict)
    added_lines: dict[str, list[tuple[int, str]]] = field(default_factory=dict)
    # True when the payload was whole files ("## File:" blocks, full audit)
    # rather than a unified diff. Every line of every file is then "in scope".
    full_file: bool = False

    def resolve_file(self, file: str) -> str:
        """
        Map a path reported by an agent onto a path in this diff.
        LLMs often return a basename ("login.py") or drop a prefix
        ("auth/login.py" for "src/auth/login.py").
        """
        return next(iter(self.files_named(file)), _normalize_path(file))

    def files_named(self, file: str) -> list[str]:
        """Every file of the diff that an agent can mean by this path."""
        for exact in (file.strip().replace("\\", "/"), _normalize_path(file)):
            if exact in self.added_lines or exact in self.hunks_by_file:
                return [exact]
        short = _normalize_path(file)
        found = [known for known in self.files if known.endswith("/" + short) or short.endswith("/" + known)]
        if found:
            return found
        base = short.rsplit("/", 1)[-1]
        found = [known for known in self.files if known.rsplit("/", 1)[-1] == base]
        return found if len(found) == 1 else []

    def line_in_diff(self, file: str, line: int, tolerance: int = 3) -> bool:
        if line <= 0:
            return True
        file = self.resolve_file(file)
        if self.full_file:
            total = len(self.added_lines.get(file, []))
            return 1 <= line <= total + tolerance
        for hunk in self.hunks_by_file.get(file, []):
            start, end = hunk.new_line_range()
            if start - tolerance <= line <= end + tolerance:
                return True
        return False

    def new_lines(self, file: str) -> list[tuple[int, str]]:
        """(number, text) of every line of the changed file that is shown: the added and the unchanged ones."""
        if self.full_file:
            return self.added_lines.get(file, [])
        return [
            (number, line[1:])
            for hunk in self.hunks_by_file.get(file, [])
            for number, line in enumerate((x for x in hunk.lines if x[:1] in ("+", " ", "")), hunk.new_start)
        ]

    def get_hunks_for_file(self, file: str) -> list[DiffHunk]:
        return self.hunks_by_file.get(file, [])

    def to_dict(self) -> dict:
        return {
            "files": list(self.files),
            "full_file": self.full_file,
            "added_lines": {
                path: [[num, content] for num, content in lines]
                for path, lines in self.added_lines.items()
            },
            "hunks_by_file": {
                path: [
                    {
                        "file": h.file,
                        "old_start": h.old_start,
                        "new_start": h.new_start,
                        "new_line_count": h.new_line_count,
                        "lines": h.lines,
                    }
                    for h in hunks
                ]
                for path, hunks in self.hunks_by_file.items()
            },
        }

    @classmethod
    def from_dict(cls, data: dict) -> ParsedDiff:
        parsed = cls(
            files=list(data.get("files", [])),
            full_file=bool(data.get("full_file", False)),
        )
        for path, lines in (data.get("added_lines") or {}).items():
            parsed.added_lines[path] = [(int(num), content) for num, content in lines]
        for path, hunks in (data.get("hunks_by_file") or {}).items():
            parsed.hunks_by_file[path] = [
                DiffHunk(
                    file=h["file"],
                    old_start=h["old_start"],
                    new_start=h["new_start"],
                    new_line_count=h["new_line_count"],
                    lines=list(h.get("lines", [])),
                )
                for h in hunks
            ]
        return parsed


def is_noise(path: str) -> bool:
    """Lock files and the like: long, and nobody edits them by hand."""
    return path.rsplit("/", 1)[-1].lower() in NOISE_NAMES or path.startswith(".pulse/") or "/.pulse/" in path


def _unquote(name: str) -> str:
    """git puts a name with unusual characters in quotes: "caf\\303\\251.py"."""
    if len(name) < 2 or name[0] != '"' or name[-1] != '"':
        return name

    def char(m: re.Match[bytes]) -> bytes:
        text = m[1].decode()
        return bytes([int(text, 8) if text.isdigit() else _ESCAPES.get(text, ord(text))])

    return re.sub(rb'\\([0-7]{3}|[abtnvfr"\\])', char, name[1:-1].encode()).decode("utf-8", errors="replace")


def path_in_header(line: str) -> Optional[str]:
    """The name after the change, from a line like: diff --git a/old.py b/new.py"""
    names = line.removeprefix("diff --git ").rstrip("\r\n")
    if names.endswith('"'):
        start = names.rfind(' "b/')
        return _unquote(names[start + 1:])[2:] if start >= 0 else None
    half = len(names) // 2
    if names[half:half + 1] == " " and names[2:half] == names[half + 3:]:
        return names[half + 3:]  # the same name twice, whatever is in it
    _, found, new = names.rpartition(" b/")
    return new if found else None


def is_whole_files(diff: str) -> bool:
    """A full audit sends "## File: name" blocks instead of a diff."""
    return diff.lstrip().startswith("## File:")


def split_files(diff: str) -> list[tuple[Optional[str], str]]:
    """(path, its part of the text) for every file. Text before the first file has no path."""
    whole = is_whole_files(diff)
    parts = []
    for part in re.split(r"(?=^## File: )" if whole else r"(?=^diff --git )", diff, flags=re.MULTILINE):
        first = part.partition("\n")[0]
        if first.startswith("## File: ") and whole:
            parts.append((first.removeprefix("## File: ").strip(), part))
        elif first.startswith("diff --git "):
            parts.append((path_in_header(first), part))
        elif part.strip():
            parts.append((None, part))
    return parts


def drop_files(
    diff: str, changed_files: list[str], unwanted: Callable[[str], bool]
) -> tuple[str, list[str], list[str]]:
    """(diff, files, removed names) without the files nobody wants reviewed."""
    parts = split_files(diff)
    removed = list(dict.fromkeys(f for f in [*(path for path, _ in parts if path), *changed_files] if unwanted(f)))
    if not removed:
        return diff, changed_files, []
    kept = [text for path, text in parts if path not in removed]
    if is_whole_files(diff):
        text = "\n\n".join(t.strip() for t in kept)
    else:
        text = "".join(t if t.endswith("\n") else t + "\n" for t in kept)
    return text, [f for f in changed_files if f not in removed], removed


def _normalize_path(raw: str) -> str:
    path = raw.strip()
    if path.startswith("a/") or path.startswith("b/"):
        path = path[2:]
    return path.replace("\\", "/")


def _parse_whole_files(diff: str) -> ParsedDiff:
    parsed = ParsedDiff(full_file=True)
    for path, part in split_files(diff):
        if not path or is_noise(path):
            continue
        rows = part.strip().split("\n")[1:]
        if rows and rows[0].startswith("```"):  # the fence is not a line of the file
            rows = rows[1:-1] if rows[-1].strip() == "```" else rows[1:]
        if rows and not rows[-1]:
            rows.pop()
        parsed.files.append(path)
        parsed.hunks_by_file.setdefault(path, [])
        parsed.added_lines[path] = [(number, row.removesuffix("\r")) for number, row in enumerate(rows, start=1)]
    return parsed


def parse_diff(diff: str) -> ParsedDiff:
    """Parse a unified diff into structured hunks."""
    if not diff or not diff.strip():
        return ParsedDiff()
    if is_whole_files(diff):
        return _parse_whole_files(diff)

    parsed = ParsedDiff()
    by_git = re.search(r"^diff --git ", diff, re.MULTILINE) is not None
    file: Optional[str] = None
    hunk: Optional[DiffHunk] = None
    old_left = new_left = number = 0  # lines the hunk still has, by its own header
    before = ""

    def begin(path: Optional[str]) -> Optional[str]:
        if not path or is_noise(path):
            return None
        if path not in parsed.hunks_by_file:
            parsed.files.append(path)
            parsed.hunks_by_file[path] = []
            parsed.added_lines[path] = []
        return path

    for line in diff.split("\n"):  # splitlines() would also split at a form feed inside a line
        line = line.removesuffix("\r")
        if line.startswith("diff --git "):
            file, hunk = begin(path_in_header(line)), None
            continue
        numbers = HUNK_HEADER.match(line)
        if numbers:
            number = int(numbers[3])
            old_left, new_left = (int(n) if n else 1 for n in (numbers[2], numbers[4]))
            hunk = DiffHunk(file=file, old_start=int(numbers[1]), new_start=number, new_line_count=0) if file else None
            if hunk:
                parsed.hunks_by_file[file].append(hunk)
            continue
        inside = old_left > 0 or new_left > 0
        if not by_git and not (hunk and inside) and line.startswith(("--- ", "+++ ")):
            name = _normalize_path(_unquote(line[4:].split("\t")[0].strip()))
            if line[0] == "-":
                before = name
            else:
                file = begin(before if name == "/dev/null" else name)
            hunk = None
            continue
        if hunk is None:
            continue
        # an added "++ x" looks like "+++ x": inside a hunk only the first sign counts
        if line.startswith("+"):
            parsed.added_lines[file].append((number, line[1:]))
            new_left -= 1
        elif line.startswith("-"):
            old_left -= 1
        elif line.startswith(" ") or (not line and inside):
            old_left -= 1
            new_left -= 1
        elif not line:
            continue
        hunk.lines.append(line)
        if line[:1] in ("+", " ", ""):
            # context lines exist in the new file too: without them the hunk's range ends early
            hunk.new_line_count += 1
            number += 1
    return parsed


def format_hunks_for_file(parsed: ParsedDiff, file_path: str) -> str:
    """Format hunks for a single file as diff text for the repair agent."""
    hunks = parsed.get_hunks_for_file(file_path)
    if not hunks:
        return ""
    parts = [f"--- a/{file_path}", f"+++ b/{file_path}"]
    for hunk in hunks:
        count = max(hunk.new_line_count, 1)
        parts.append(f"@@ -{hunk.old_start},1 +{hunk.new_start},{count} @@")
        parts.extend(hunk.lines)
    return "\n".join(parts)


def content_matches_diff(content: str, added: list[tuple[int, str]]) -> bool:
    """
    True when every added line of the diff appears at the same line number in
    `content`. False means the file on disk is a different version (e.g. a
    GitHub PR that isn't checked out) and must not be used for line-based context.
    """
    if not added:
        return True
    lines = content.split("\n")
    for num, text in added:
        if num < 1 or num > len(lines) or lines[num - 1].rstrip() != text.rstrip():
            return False
    return True
