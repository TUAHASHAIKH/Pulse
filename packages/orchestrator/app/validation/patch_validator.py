"""
Validate LLM-generated patches before marking repair as succeeded.
"""

from __future__ import annotations

import subprocess
from dataclasses import dataclass
from pathlib import Path

from app.utils.logger import setup_logger
from app.validation import patches

logger = setup_logger("pulse.validation.patch")


@dataclass
class PatchValidation:
    valid: bool
    message: str
    cleaned_patch: str = ""


def _named(path: str) -> str:
    return path.replace("\\", "/").lstrip("/")


def _is_short_for(path: str, target: str) -> bool:
    """The AI left out the first folders: "auth/login.py" for "src/auth/login.py"."""
    return target.endswith("/" + path) or path.endswith("/" + target)


def validate_patch(
    patch: str,
    project_root: str,
    target_file: str,
) -> PatchValidation:
    """
    Check that a patch fits the project and changes only the file of the finding.
    The cleaned patch has the line numbers and lines of the file as it is now.
    """
    changes = patches.parse(patch)
    if not changes:
        return PatchValidation(False, "Empty patch after cleaning" if not patch.strip() else "Patch has no file headers or no changes")

    root = Path(project_root)
    if not root.is_dir():
        return PatchValidation(False, f"Project root not found: {project_root}", cleaned_patch=patches.clean(patch))

    target = _named(target_file)
    for change in changes:
        path = _named(change.path)
        if path != target and (not _is_short_for(path, target) or (root / path).is_file()):
            return PatchValidation(
                False,
                f"Patch modifies '{change.path}' but finding is in '{target_file}'",
            )
        change.path = target
    cleaned = patches.write(changes)

    try:
        fitted = patches.fit(cleaned, root)
        return PatchValidation(True, "Patch applies cleanly", cleaned_patch=fitted.patch.replace("\r\n", "\n"))
    except patches.DoesNotFit as e:
        reason = str(e)

    # the same code occurs more than once: git takes the place nearest to the line number
    try:
        result = subprocess.run(
            ["git", "apply", "--check", "-"],
            input=cleaned.encode("utf-8"), cwd=str(root), capture_output=True, timeout=30,
        )
    except FileNotFoundError:
        return PatchValidation(False, "git not found on PATH — cannot verify patch", cleaned_patch=cleaned)
    except subprocess.TimeoutExpired:
        return PatchValidation(False, "git apply --check timed out", cleaned_patch=cleaned)
    if result.returncode == 0:
        return PatchValidation(True, "Patch applies cleanly", cleaned_patch=cleaned)
    said = result.stderr.decode("utf-8", errors="replace").strip()
    return PatchValidation(False, f"{reason}\n{said}"[:2000], cleaned_patch=cleaned)
