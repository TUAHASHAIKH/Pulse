"""
Post-parse filters applied to agent findings before dedup.

1. Drop findings below the confidence threshold.
2. Cap how many findings are kept, most severe first:
     - per file   (max_findings_per_file)  — one noisy file can't crowd out the rest
     - per agent  (max_findings_per_agent) — overall noise budget
   Critical findings are NEVER dropped by a cap: a real vulnerability must not
   disappear because the diff happened to be large.
"""

from collections import defaultdict

from app.models.agent_models import Finding, Severity
from app.settings_store import get_setting
from app.utils.logger import setup_logger

logger = setup_logger("pulse.validation.filters")

SEVERITY_RANK = {
    Severity.CRITICAL: 3,
    Severity.WARNING: 2,
    Severity.INFO: 1,
}


def _rank(f: Finding) -> tuple[int, float]:
    return SEVERITY_RANK.get(f.severity, 0), f.confidence or 0.0


def apply_post_parse_filters(findings: list[Finding], agent_name: str) -> list[Finding]:
    """Drop low-confidence findings and cap non-critical findings per file and per agent."""
    min_confidence = float(get_setting("min_confidence_threshold", 0.6))
    max_per_file = int(get_setting("max_findings_per_file", 3))
    max_per_agent = int(get_setting("max_findings_per_agent", 10))

    confident: list[Finding] = []
    for finding in findings:
        confidence = finding.confidence if finding.confidence is not None else 0.0
        if confidence < min_confidence:
            logger.debug(
                f"{agent_name}: dropped '{finding.title}' "
                f"(confidence {confidence:.2f} < {min_confidence})"
            )
            continue
        confident.append(finding)

    confident.sort(key=_rank, reverse=True)

    kept: list[Finding] = []
    per_file: dict[str, int] = defaultdict(int)
    dropped = 0
    for finding in confident:
        is_critical = finding.severity == Severity.CRITICAL
        over_file = per_file[finding.file] >= max_per_file
        over_agent = len(kept) >= max_per_agent
        if not is_critical and (over_file or over_agent):
            dropped += 1
            continue
        kept.append(finding)
        per_file[finding.file] += 1

    if dropped:
        logger.info(
            f"{agent_name}: capped findings (≤{max_per_file}/file, ≤{max_per_agent}/agent, "
            f"criticals always kept) — dropped {dropped}"
        )

    return kept
