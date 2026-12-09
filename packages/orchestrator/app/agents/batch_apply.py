"""
Pulse Orchestrator — Apply all fixes together

Applying fixes one by one can fail half way: a patch written against the
original code may no longer match once another fix (or the user) changed the
file. This applies a set of fixes as one step:

  1. Copy every file the patches touch into a temporary folder.
  2. Apply the patches there one after another (same appliers as a single fix).
  3. Only if every patch fits, write the resulting files back to the project.

So either all of them land or nothing changes. A dry run (the default) does
steps 1-2 and reports which fixes fit, which were already applied, and which
conflict. A conflicting fix can be regenerated against the current code
(POST /api/repair) and the rest applied with `only`.
"""

from __future__ import annotations

import shutil
import subprocess
import tempfile
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Iterable, Optional

from app.agents.fix_applicator import _clean_patch, _parse_patch_hunks, apply_locally
from app.models.agent_models import RepairResult
from app.utils.logger import setup_logger

logger = setup_logger("pulse.fix.batch")

APPLICABLE = {"succeeded"}


@dataclass
class PatchOutcome:
    finding_index: int
    finding_indices: list[int]
    title: str
    file: str
    status: str            # fits | already_applied | conflict | skipped
    message: str = ""


@dataclass
class BatchResult:
    success: bool
    dry_run: bool
    message: str
    outcomes: list[PatchOutcome] = field(default_factory=list)
    files_changed: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "success": self.success,
            "dry_run": self.dry_run,
            "message": self.message,
            "outcomes": [asdict(o) for o in self.outcomes],
            "files_changed": self.files_changed,
        }


def touched_files(patch: str) -> list[str]:
    return list(_parse_patch_hunks(_clean_patch(patch)).keys())


def _safe_path(root: Path, rel: str) -> Optional[Path]:
    """The file inside root, or None if the path would leave it."""
    target = (root / rel).resolve()
    try:
        target.relative_to(root.resolve())
    except ValueError:
        return None
    return target


def _already_applied(patch: str, cwd: Path) -> bool:
    """True if reversing the patch would apply cleanly, i.e. it is already in the files."""
    with tempfile.NamedTemporaryFile("w", suffix=".patch", delete=False, encoding="utf-8") as f:
        f.write(_clean_patch(patch))
        name = f.name
    try:
        res = subprocess.run(
            ["git", "apply", "-R", "--check", "--ignore-space-change", "--ignore-whitespace", name],
            cwd=cwd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30,
        )
        return res.returncode == 0
    except Exception:
        return False
    finally:
        Path(name).unlink(missing_ok=True)


def _outcome(r: RepairResult, status: str, message: str = "") -> PatchOutcome:
    return PatchOutcome(
        finding_index=r.finding_index,
        finding_indices=list(r.finding_indices or [r.finding_index]),
        title=r.finding_title,
        file=r.finding_file,
        status=status,
        message=message,
    )


async def apply_all(
    repairs: Iterable[RepairResult],
    project_root: str,
    *,
    include_unverified: bool = False,
    only: Optional[list[int]] = None,
    dry_run: bool = True,
) -> BatchResult:
    """
    Check (dry_run) or apply a set of fixes as one step. `only` limits it to
    the repairs whose finding_index is listed.
    """
    root = Path(project_root)
    if not root.is_dir():
        return BatchResult(False, dry_run, f"Project directory not found: {project_root}")

    allowed = APPLICABLE | ({"unverified"} if include_unverified else set())
    chosen: list[RepairResult] = []
    outcomes: list[PatchOutcome] = []
    for r in sorted(repairs, key=lambda r: r.finding_index):
        if only is not None and r.finding_index not in only:
            continue
        if not (r.patch or "").strip() or r.status.value == "failed":
            continue
        if r.status.value not in allowed:
            outcomes.append(_outcome(r, "skipped", "Not verified by tests — review it and apply it on its own"))
            continue
        chosen.append(r)

    if not chosen:
        return BatchResult(False, dry_run, "No fixes to apply.", outcomes)

    staging = Path(tempfile.mkdtemp(prefix="pulse-apply-"))
    try:
        # 1. copy every touched file that exists into the staging folder
        originals: dict[str, bytes] = {}
        for r in chosen:
            for rel in touched_files(r.patch):
                src = _safe_path(root, rel)
                if src is None or rel in originals or not src.is_file():
                    continue
                dst = staging / rel
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src, dst)
                originals[rel] = src.read_bytes()

        # 2. apply one after another in the staging folder
        for r in chosen:
            files = touched_files(r.patch)
            missing = [f for f in files if f not in originals]
            if missing:
                outcomes.append(_outcome(r, "conflict", f"File not found: {', '.join(missing)}"))
                continue
            if _already_applied(r.patch, staging):
                outcomes.append(_outcome(r, "already_applied", "Already in your files"))
                continue
            res = await apply_locally(r.patch, str(staging))
            if res.success:
                outcomes.append(_outcome(r, "fits"))
            else:
                outcomes.append(_outcome(
                    r, "conflict",
                    "No longer matches the file (it changed after this fix was written). "
                    "Regenerate it against the current code.",
                ))

        conflicts = [o for o in outcomes if o.status == "conflict"]
        fits = [o for o in outcomes if o.status == "fits"]
        changed = [rel for rel, data in originals.items() if (staging / rel).read_bytes() != data]

        if conflicts:
            msg = f"{len(fits)} fix(es) fit together; {len(conflicts)} no longer match your files."
            if not dry_run:
                msg += " Nothing was changed."
            return BatchResult(False, dry_run, msg, outcomes, changed)

        if not fits:
            return BatchResult(True, dry_run, "Every fix is already in your files.", outcomes, [])

        if dry_run:
            return BatchResult(True, True, f"All {len(fits)} fix(es) fit together.", outcomes, changed)

        # 3. every patch fits: write the results back
        written: list[str] = []
        try:
            for rel in changed:
                target = _safe_path(root, rel)
                if target is None:
                    continue
                target.write_bytes((staging / rel).read_bytes())
                written.append(rel)
        except OSError as e:
            for rel in written:  # put back what was already written
                target = _safe_path(root, rel)
                if target is not None:
                    target.write_bytes(originals[rel])
            return BatchResult(False, False, f"Could not write {rel}: {e}. Nothing was changed.", outcomes)

        logger.info(f"Applied {len(fits)} fix(es) to {len(written)} file(s)")
        return BatchResult(
            True, False,
            f"Applied {len(fits)} fix(es) to {len(written)} file(s). Changes are unstaged — commit when ready.",
            outcomes, written,
        )
    finally:
        shutil.rmtree(staging, ignore_errors=True)
