"""
Build enriched file context for reviewer and repair agents.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Optional

from app.context.diff_parser import ParsedDiff, content_matches_diff, parse_diff
from app.context.enclosing import build_enclosing_context
from app.utils.files import inside
from app.utils.logger import setup_logger

logger = setup_logger("pulse.context")

MAX_FILE_CHARS = 12000
MAX_CONTEXT_CHARS = 8000
MAX_FILE_LINES = 500
FIRST_ROWS = 30      # of a long file: usually its imports
LONGEST_ROW = 2000   # characters; a minified file is one row

IMPORT_PATTERNS = [
    re.compile(r"^\s*import\s+.+$", re.MULTILINE),
    re.compile(r"^\s*from\s+\S+\s+import\s+.+$", re.MULTILINE),
    re.compile(r"^\s*require\s*\(\s*['\"].+['\"]\s*\)", re.MULTILINE),
    re.compile(r"^\s*const\s+.+\s*=\s*require\s*\(", re.MULTILINE),
]

TEST_SUFFIXES = (
    ".test.ts", ".test.tsx", ".test.js", ".test.jsx",
    ".spec.ts", ".spec.tsx", ".spec.js", ".spec.jsx",
)
TEST_PREFIXES = ("test_", "tests/test_")


def _read_file_safe(path: Path, max_lines: int = MAX_FILE_LINES) -> Optional[str]:
    try:
        if not path.is_file():
            return None
        text = path.read_text(encoding="utf-8", errors="replace")
        lines = text.splitlines()
        if len(lines) > max_lines:
            lines = lines[:max_lines]
            text = "\n".join(lines) + "\n... (truncated)"
        if len(text) > MAX_FILE_CHARS:
            text = text[:MAX_FILE_CHARS] + "\n... (truncated)"
        return text
    except OSError as e:
        logger.debug(f"Could not read {path}: {e}")
        return None


def _extract_imports(content: str) -> list[str]:
    imports: list[str] = []
    for pattern in IMPORT_PATTERNS:
        imports.extend(m.group(0).strip() for m in pattern.finditer(content))
    return imports[:20]


def _find_test_file(project_root: Path, file_path: str) -> Optional[Path]:
    p = Path(file_path)
    stem = p.stem
    parent = project_root / p.parent

    candidates = [
        parent / f"{stem}.test{p.suffix}",
        parent / f"{stem}.spec{p.suffix}",
        parent / "__tests__" / f"{stem}{p.suffix}",
        project_root / "tests" / f"test_{stem}.py",
        project_root / "tests" / f"{stem}_test.py",
    ]
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return None


def _resolve_file(project_root: Path, file_path: str) -> Optional[Path]:
    """
    The file in the project. The path can come from an AI's answer, so it must
    not lead out of the project, or to the API key in .pulse/config.json.
    """
    path = inside(project_root, file_path.replace("\\", "/").lstrip("/"))
    return path if path and path.is_file() else None


def build_review_context(
    diff: str,
    changed_files: list[str],
    project_root: Optional[str] = None,
) -> tuple[str, ParsedDiff, list[str]]:
    """
    Build related context string, parsed diff, and normalized changed_files list.
    """
    parsed = parse_diff(diff)
    files = list(changed_files) if changed_files else list(parsed.files)

    if not project_root:
        return "", parsed, files

    root = Path(project_root)
    if not root.is_dir():
        return "", parsed, files

    parts: list[str] = []
    total_chars = 0

    parts.append("## Related Context (read-only — do NOT flag issues here unless the diff breaks them)")
    parts.append("Use this to avoid false claims about code that exists elsewhere.")
    parts.append("")

    for file_path in files[:10]:
        resolved = _resolve_file(root, file_path)
        if not resolved:
            continue

        content = _read_file_safe(resolved)
        if not content:
            continue

        imports = _extract_imports(content)
        if imports:
            block = f"### Imports in `{file_path}`\n" + "\n".join(f"- `{i}`" for i in imports)
            if total_chars + len(block) > MAX_CONTEXT_CHARS:
                break
            parts.append(block)
            parts.append("")
            total_chars += len(block)

        test_file = _find_test_file(root, file_path)
        if test_file:
            test_content = _read_file_safe(test_file, max_lines=80)
            if test_content:
                block = (
                    f"### Related test `{test_file.relative_to(root).as_posix()}`\n"
                    f"```\n{test_content}\n```"
                )
                if total_chars + len(block) > MAX_CONTEXT_CHARS:
                    break
                parts.append(block)
                parts.append("")
                total_chars += len(block)

        sibling_dir = resolved.parent
        if sibling_dir.is_dir():
            siblings = [
                p.name for p in sibling_dir.iterdir()
                if p.is_file() and p.name != resolved.name
            ][:8]
            if siblings:
                block = f"### Sibling files in `{resolved.parent.relative_to(root).as_posix()}/`\n"
                block += ", ".join(siblings)
                if total_chars + len(block) <= MAX_CONTEXT_CHARS:
                    parts.append(block)
                    parts.append("")
                    total_chars += len(block)

    # Syntax errors are no longer injected here for every agent: they come from
    # app.static_analysis and go only to the code quality agent.
    related = "\n".join(parts) if len(parts) > 3 else ""
    surrounding = _surrounding_code(root, files, parsed)
    context = "\n\n".join(p for p in (surrounding, related) if p)
    return context, parsed, files


def _surrounding_code(root: Path, files: list[str], parsed: ParsedDiff) -> str:
    """Whole enclosing functions around each change (diff reviews only)."""
    if parsed.full_file:
        return ""  # full audits already send whole files
    sources: dict[str, str] = {}
    added_by_file: dict[str, list[int]] = {}
    for file_path in files[:10]:
        added = parsed.added_lines.get(file_path, [])
        if not added:
            continue
        resolved = _resolve_file(root, file_path)
        if not resolved:
            continue
        try:
            content = resolved.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        if not content_matches_diff(content, added):
            continue  # disk has a different version (e.g. un-checked-out PR)
        sources[file_path] = content
        added_by_file[file_path] = [num for num, _ in added]
    return build_enclosing_context(sources, added_by_file)


def read_full_file(project_root: Optional[str], file_path: str) -> Optional[str]:
    """The complete text of a project file, or None."""
    resolved = _resolve_file(Path(project_root), file_path) if project_root else None
    if not resolved:
        return None
    try:
        return resolved.read_text(encoding="utf-8", errors="replace")
    except OSError as e:
        logger.debug(f"Could not read {resolved}: {e}")
        return None


def around(text: str, lines: list[int], limit: int = MAX_FILE_CHARS) -> str:
    """
    A file for a prompt: all of it, or when it is long its first lines (the
    imports) and as much as fits around `lines`. What is left out is marked.
    """
    rows = text.splitlines()
    if len(text) <= limit and len(rows) <= MAX_FILE_LINES:
        return text
    rows = [row[:LONGEST_ROW] for row in rows]
    centres = sorted({min(line, len(rows)) - 1 for line in lines if line > 0}) or [0]
    order = [*centres, *range(min(FIRST_ROWS, len(rows)))]
    order += [i for step in range(1, len(rows)) for c in centres for i in (c - step, c + step)]
    keep: set[int] = set()
    size = 0
    for i in order:
        if i in keep or not 0 <= i < len(rows):
            continue
        size += len(rows[i]) + 1
        if size > limit:
            break
        keep.add(i)
    out: list[str] = []
    last = -1
    for i in [*sorted(keep), len(rows)]:
        if i > last + 1:
            out.append(f"... (lines {last + 2} to {i} are not shown)")
        if i < len(rows):
            out.append(rows[i])
        last = i
    return "\n".join(out)
