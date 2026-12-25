"""
Enclosing-code context: show agents the whole function/class around each change.

A diff hunk shows 3 lines either side of a change. Judging `cur.execute(query)`
needs to see where `query` came from, which is usually earlier in the same
function. For every changed region this module finds the smallest enclosing
function (or class, or a window if there is none) in the file on disk and
renders it with line numbers, which also helps agents report correct lines.

  Python            ast (exact)
  brace languages   signature + brace matching (JS/TS, Java, C#, Go, Rust, PHP, C/C++)
  anything else     a window of lines around the change

Regions fully made of added lines are skipped (the diff already shows them).
"""

from __future__ import annotations

import ast
import re
from functools import cache
from pathlib import Path

MAX_REGION_LINES = 80        # bigger functions are trimmed to a window around the change
WINDOW = 15                  # lines either side when trimming / no function found
MAX_TOTAL_CHARS = 9000       # budget for this whole section
LONGEST_SIGNATURE = 500      # characters; longer lines are data or minified code

BRACE_EXTS = {
    ".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx", ".mts", ".cts",
    ".java", ".cs", ".go", ".rs", ".php", ".c", ".cc", ".cpp", ".h", ".hpp",
    ".kt", ".swift", ".scala", ".dart",
}

# A line that starts a function/method/class in common brace languages
SIGNATURE = re.compile(
    r"""^\s*(
        (export\s+)?(default\s+)?(async\s+)?function\b             # function f(
      | (export\s+)?(abstract\s+)?class\b                          # class X
      | (export\s+)?(const|let|var)\s+\w+\s*=\s*(async\s*)?(\([^)]*\)|\w+)\s*=>   # const f = () =>
      | (public|private|protected|static|internal|override|async|final|virtual|\s)*
        [\w<>\[\],\s\.\?]*\s+\w+\s*\([^;]*\)\s*(throws\s+[\w\.,\s]+)?\s*\{?\s*$     # typed method
      | (async\s+)?\w+\s*\([^;]*\)\s*\{\s*$                        # method(args) {
      | func\b                                                     # Go
      | (pub\s+)?(async\s+)?fn\b                                   # Rust
    )""",
    re.VERBOSE,
)
CONTROL_WORDS = re.compile(r"^\s*(if|for|while|switch|catch|else|do|try|return|with)\b")


def _python_regions(source: str, lines_of_interest: list[int]) -> list[tuple[int, int]]:
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return []
    nodes = [
        n for n in ast.walk(tree)
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
        and getattr(n, "end_lineno", None)
    ]
    regions = []
    for line in lines_of_interest:
        covering = [n for n in nodes if n.lineno <= line <= n.end_lineno]  # type: ignore[operator]
        if not covering:
            continue
        # smallest enclosing; prefer a function over the class around it
        best = min(covering, key=lambda n: (n.end_lineno - n.lineno))  # type: ignore[operator]
        start = min([best.lineno] + [d.lineno for d in getattr(best, "decorator_list", [])])
        regions.append((start, best.end_lineno))  # type: ignore[arg-type]
    return regions


def _brace_end(lines: list[str], start_idx: int) -> int | None:
    """Index of the line closing the block that opens at/after start_idx."""
    depth, opened = 0, False
    for i in range(start_idx, min(len(lines), start_idx + 2000)):
        code = re.sub(r"//.*$", "", lines[i])
        code = re.sub(r"(['\"`])(?:\\.|(?!\1).)*\1", "", code)  # drop string literals
        for ch in code:
            if ch == "{":
                depth += 1
                opened = True
            elif ch == "}":
                depth -= 1
                if opened and depth == 0:
                    return i
        if not opened and i > start_idx + 3:  # signature without a body
            return None
    return None


def _brace_regions(lines: list[str], lines_of_interest: list[int]) -> list[tuple[int, int]]:
    @cache  # neighbouring lines ask about the same functions again and again
    def end_of(s: int) -> int | None:
        """Last line of the function that starts here, or None when none does."""
        text = lines[s].strip()  # the pattern gets slow with a deep indentation
        if len(text) > LONGEST_SIGNATURE or CONTROL_WORDS.match(text) or not SIGNATURE.match(text):
            return None
        return _brace_end(lines, s)

    regions = []
    for line in lines_of_interest:
        idx = line - 1
        for s in range(min(idx, len(lines) - 1), max(-1, idx - 400), -1):
            end = end_of(s)
            if end is not None and idx <= end:
                regions.append((s + 1, end + 1))
                break
    return regions


def _trim(region: tuple[int, int], focus: list[int]) -> tuple[int, int]:
    start, end = region
    if end - start + 1 <= MAX_REGION_LINES:
        return region
    inside = [l for l in focus if start <= l <= end] or [start]
    return max(start, min(inside) - WINDOW), min(end, max(inside) + WINDOW)


def _merge(regions: list[tuple[int, int]]) -> list[tuple[int, int]]:
    merged: list[tuple[int, int]] = []
    for s, e in sorted(set(regions)):
        if merged and s <= merged[-1][1] + 1:
            merged[-1] = (merged[-1][0], max(merged[-1][1], e))
        else:
            merged.append((s, e))
    return merged


def enclosing_function(file_path: str, source: str, line: int) -> tuple[int, int] | None:
    """1-based inclusive (start, end) of the smallest function/class around `line`, if found."""
    ext = Path(file_path).suffix.lower()
    if ext == ".py":
        regions = _python_regions(source, [line])
    elif ext in BRACE_EXTS:
        regions = _brace_regions(source.splitlines(), [line])
    else:
        return None
    return regions[0] if regions else None


def enclosing_regions(file_path: str, source: str, added_lines: list[int]) -> list[tuple[int, int]]:
    """1-based inclusive (start, end) regions worth showing for these added lines."""
    if not added_lines:
        return []
    lines = source.splitlines()
    ext = Path(file_path).suffix.lower()
    if ext == ".py":
        regions = _python_regions(source, added_lines)
    elif ext in BRACE_EXTS:
        regions = _brace_regions(lines, added_lines)
    else:
        regions = []

    covered = {l for s, e in regions for l in range(s, e + 1)}
    for l in added_lines:  # no function found → a window around the change
        if l not in covered:
            regions.append((max(1, l - WINDOW), min(len(lines), l + WINDOW)))

    added = set(added_lines)
    result = []
    for region in _merge([_trim(r, added_lines) for r in regions]):
        s, e = region
        if all(l in added or not lines[l - 1].strip() for l in range(s, min(e, len(lines)) + 1)):
            continue  # the diff already shows every non-blank line of it
        result.append(region)
    return result


def render_enclosing(file_path: str, source: str, regions: list[tuple[int, int]], added_lines: list[int]) -> str:
    lines = source.splitlines()
    added = set(added_lines)
    blocks = []
    for s, e in regions:
        body = "\n".join(
            f"{n:>5}{'+' if n in added else ' '} {lines[n - 1]}" for n in range(s, min(e, len(lines)) + 1)
        )
        blocks.append(f"### `{file_path}` lines {s}–{e}\n```\n{body}\n```")
    return "\n\n".join(blocks)


def build_enclosing_context(files: dict[str, str], added_by_file: dict[str, list[int]]) -> str:
    """files: path → current content (already checked to match the diff)."""
    parts: list[str] = []
    total = 0
    for path, source in files.items():
        added = sorted(added_by_file.get(path, []))
        src_lines = source.splitlines()
        # blank added lines don't need context of their own
        focus = [l for l in added if 1 <= l <= len(src_lines) and src_lines[l - 1].strip()]
        regions = enclosing_regions(path, source, focus)
        if not regions:
            continue
        block = render_enclosing(path, source, regions, added)
        if total + len(block) > MAX_TOTAL_CHARS:
            continue  # the next file may still fit
        parts.append(block)
        total += len(block)
    if not parts:
        return ""
    return (
        "## Surrounding Code (read-only)\n"
        "The full functions around each change, from the current file. Lines marked `+` "
        "are the changed lines under review — report issues only on those, but use the rest "
        "to understand data flow. The numbers are the real line numbers: use them in `line`.\n\n"
        + "\n\n".join(parts)
    )
