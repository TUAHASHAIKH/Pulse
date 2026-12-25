"""
Suppressions — let users silence false positives so they stop coming back.

Three sources, all local to the user's project:

1. `.pulseignore` (project root): gitignore-style path patterns. Matching files
   are removed from the diff BEFORE review — never sent to the LLM.
       # comments, blank lines ignored
       dist             file or directory with this name, anywhere in the tree
       dist/            only a directory
       /legacy/         directory at the root only
       *.min.js         basename glob
       src/gen/*.py     path glob from the root
       **/gen/*.py      path glob from any directory

2. Inline comments on the flagged line or the line above:
       x = eval(cmd)  # pulse-ignore
       // pulse-ignore[sql-injection]          (only that category)
       # pulse-ignore[sql-injection, xss]

3. Dashboard "false positive" feedback (.pulse/agent_feedback.json): stored with
   a fingerprint of category + file + normalized evidence, so the finding stays
   suppressed when the code moves to a different line.
"""

from __future__ import annotations

import fnmatch
import hashlib
import json
import re
from pathlib import Path, PurePosixPath
from typing import Optional

from app.context.diff_parser import ParsedDiff
from app.models.agent_models import AgentResult, Finding
from app.utils.files import read_text
from app.utils.logger import setup_logger
from app.validation.secret_scrub import scrub_evidence

logger = setup_logger("pulse.suppression")

PULSEIGNORE = ".pulseignore"
INLINE_IGNORE = re.compile(r"pulse-ignore(?:\[([^\]]*)\])?", re.IGNORECASE)


# ─── Fingerprints ───

def _normalize_code(text: str) -> str:
    lines = [l.lstrip("+").strip() for l in (text or "").splitlines()]
    return " ".join(" ".join(l.split()) for l in lines if l)


def fingerprint(category: str, file: str, evidence: str) -> str:
    """Stable across line moves and whitespace changes; changes if the code changes."""
    raw = "|".join([
        (category or "").lower().strip(),
        PurePosixPath((file or "").replace("\\", "/")).as_posix().lstrip("./"),
        _normalize_code(evidence),
    ])
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


# ─── .pulseignore ───

def load_pulseignore(project_root: Optional[str]) -> list[str]:
    if not project_root:
        return []
    path = Path(project_root) / PULSEIGNORE
    if not path.is_file():
        return []
    try:
        lines = read_text(path).splitlines()
    except OSError:
        return []
    return [l.strip() for l in lines if l.strip() and not l.strip().startswith("#")]


def is_ignored_path(rel_path: str, patterns: list[str]) -> bool:
    """The same rules as .gitignore: a pattern that matches a folder covers all that is in it."""
    names = rel_path.replace("\\", "/").removeprefix("./").split("/")
    paths = ["/".join(names[:n]) for n in range(1, len(names) + 1)]  # each folder, then the file itself
    for pat in patterns:
        folders_only = pat.endswith("/")
        from_the_root = "/" in pat.rstrip("/")
        pat = pat.strip("/")
        candidates = (paths if from_the_root else names)[: -1 if folders_only else None]
        forms = {pat, pat.replace("**/", "")}  # "**/" also stands for no folder at all
        if any(fnmatch.fnmatch(c, form) for c in candidates for form in forms):
            return True
    return False


def filter_ignored_files(
    diff: str, changed_files: list[str], patterns: list[str]
) -> tuple[str, list[str], list[str]]:
    """Drop ignored files from a unified diff / full-file payload and the file list."""
    if not patterns:
        return diff, changed_files, []
    removed: list[str] = []
    kept_sections: list[str] = []

    full_file = diff.lstrip().startswith("## File:")
    splitter = r"(?=^## File: )" if full_file else r"(?=^diff --git )"
    for section in re.split(splitter, diff, flags=re.MULTILINE):
        if not section.strip():
            continue
        if full_file:
            m = re.match(r"## File: (.+)", section)
        else:
            m = re.match(r"diff --git a/.+? b/(.+)", section)
        path = m.group(1).strip() if m else None
        if path and is_ignored_path(path, patterns):
            removed.append(path)
            continue
        kept_sections.append(section)

    files = [f for f in changed_files if not is_ignored_path(f, patterns)]
    removed += [f for f in changed_files if f not in files and f not in removed]
    if full_file:
        new_diff = "\n\n".join(s.strip() for s in kept_sections)
    else:
        new_diff = "".join(s if s.endswith("\n") else s + "\n" for s in kept_sections)
    return new_diff, files, removed


# ─── Inline comments ───

def _inline_categories(line: str) -> Optional[set[str]]:
    """None = no marker; empty set = ignore everything; else categories."""
    m = INLINE_IGNORE.search(line)
    if not m:
        return None
    if not m.group(1):
        return set()
    return {c.strip().lower() for c in m.group(1).split(",") if c.strip()}


def _line_text(file: str, line: int, project_root: Optional[str], parsed: Optional[ParsedDiff]) -> str:
    if parsed:
        for num, text in parsed.added_lines.get(parsed.resolve_file(file), []):
            if num == line:
                return text
    if project_root:
        path = Path(project_root) / file
        try:
            lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
            if 1 <= line <= len(lines):
                return lines[line - 1]
        except OSError:
            pass
    return ""


def inline_suppressed(finding: Finding, project_root: Optional[str], parsed: Optional[ParsedDiff]) -> bool:
    for ln in (finding.line, finding.line - 1):
        if ln < 1:
            continue
        cats = _inline_categories(_line_text(finding.file, ln, project_root, parsed))
        if cats is None:
            continue
        if not cats or finding.category.lower() in cats:
            return True
    return False


# ─── Dashboard feedback ───

def feedback_path(project_root: Optional[str]) -> Optional[Path]:
    from app.settings_store import _get_settings_path
    try:
        return _get_settings_path().parent / "agent_feedback.json"
    except Exception:
        return Path(project_root) / ".pulse" / "agent_feedback.json" if project_root else None


def load_feedback(path: Optional[Path]) -> tuple[set[str], set[tuple[str, str, str]]]:
    """Returns (fingerprints, legacy (file, category, title) keys for old entries)."""
    if not path or not path.is_file():
        return set(), set()
    try:
        records = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return set(), set()
    fps, legacy = set(), set()
    for r in records if isinstance(records, list) else []:
        if r.get("fingerprint"):
            fps.add(r["fingerprint"])
        elif r.get("file") and r.get("title"):
            legacy.add((r["file"], (r.get("category") or "").lower(), r["title"]))
    return fps, legacy


# ─── Apply ───

def apply_suppressions(
    results: list[AgentResult],
    project_root: Optional[str],
    parsed: Optional[ParsedDiff] = None,
    feedback_file: Optional[Path] = None,
) -> tuple[list[AgentResult], int]:
    fps, legacy = load_feedback(feedback_file or feedback_path(project_root))
    suppressed = 0
    out: list[AgentResult] = []
    for result in results:
        kept: list[Finding] = []
        for f in result.findings:
            reason = None
            # the second form is a finding marked after it was reloaded from
            # history, where its secret had been removed
            if fingerprint(f.category, f.file, f.evidence) in fps or (
                fps and fingerprint(f.category, f.file, scrub_evidence(f.category, f.evidence)) in fps
            ):
                reason = "marked false positive"
            elif (f.file, f.category.lower(), f.title) in legacy:
                reason = "marked false positive"
            elif inline_suppressed(f, project_root, parsed):
                reason = "pulse-ignore comment"
            if reason:
                suppressed += 1
                logger.info(f"Suppressed '{f.title}' ({f.file}:{f.line}) — {reason}")
                continue
            kept.append(f)
        out.append(result.model_copy(update={"findings": kept}))
    return out, suppressed
