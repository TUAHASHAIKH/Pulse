"""
Pulse Orchestrator — Repair planner

Why: every repair used to be written against the original code, one finding
at a time. When two findings sit on the same or nearby lines (often from
different agents: a SQL injection and an undefined name on one line), each
patch is correct on its own, but once one is applied the other no longer
matches the file ("source code has been changed").

What: before repairing, group the findings whose fixes would touch the same
code, and repair each group with ONE patch that fixes all of its findings.
Groups touch separate code, so their patches can be applied in any order and
still run in parallel.

Two findings are in the same group (same file only) when either
  - their edit spans are within CONFLICT_GAP lines of each other. A unified
    diff hunk carries 3 context lines, so edits up to 2*3 lines apart overlap;
  - they are in the same small function (<= SMALL_FUNCTION lines), which a
    fix commonly rewrites as a whole.

The edit span of a finding is where its evidence (the quoted code) is found
in the file, falling back to the reported line. Deterministic, no LLM call.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional

from app.context.context_builder import read_full_file
from app.context.enclosing import enclosing_function
from app.models.agent_models import Finding, Severity

CONFLICT_GAP = 6
SMALL_FUNCTION = 40
MAX_GROUP = 5  # larger clusters are split; one patch for more issues gets unreliable

SEVERITY_RANK = {Severity.CRITICAL: 3, Severity.WARNING: 2, Severity.INFO: 1}


@dataclass
class RepairGroup:
    """Findings repaired together by one patch. `items` is worst-first."""
    file: str
    items: list[tuple[int, Finding]] = field(default_factory=list)
    start: int = 0
    end: int = 0

    @property
    def primary_index(self) -> int:
        return self.items[0][0]

    @property
    def indices(self) -> list[int]:
        return [i for i, _ in self.items]

    @property
    def findings(self) -> list[Finding]:
        return [f for _, f in self.items]

    @property
    def title(self) -> str:
        titles = [f.title for f in self.findings]
        return titles[0] if len(titles) == 1 else " + ".join(titles)


def _evidence_lines(finding: Finding) -> list[str]:
    out = []
    for raw in (finding.evidence or "").splitlines():
        text = raw[1:] if raw[:1] in "+-" else raw
        text = text.strip()
        if len(text) >= 4:  # skip "}", ")", blank lines: they match everywhere
            out.append(text)
    return out


def quoted_at(finding: Finding, lines: list[tuple[int, str]]) -> list[int]:
    """Where the quoted code is, line by line. Of several places the one nearest to the reported line."""
    found = []
    for ev in _evidence_lines(finding):
        matches = [n for n, line in lines if line.strip() == ev] or [n for n, line in lines if ev in line]
        if matches:
            found.append(min(matches, key=lambda n: abs(n - finding.line)))
    return found


def edit_span(finding: Finding, lines: Optional[list[str]]) -> tuple[int, int]:
    """1-based (start, end) of the code this finding's fix will most likely change."""
    hits = quoted_at(finding, list(enumerate(lines or [], 1))) or [max(1, finding.line)]
    return min(hits), max(hits)


def _region(file: str, source: Optional[str], line: int) -> Optional[tuple[int, int]]:
    if not source:
        return None
    region = enclosing_function(file, source, line)
    if region and region[1] - region[0] + 1 <= SMALL_FUNCTION:
        return region
    return None


def _sort_key(item: tuple[int, Finding]) -> tuple:
    idx, f = item
    return (-SEVERITY_RANK.get(f.severity, 0), -(f.confidence or 0.0), idx)


def plan_repairs(
    targets: list[tuple[Finding, int]],
    project_root: Optional[str] = None,
    sources: Optional[dict[str, str]] = None,
) -> list[RepairGroup]:
    """
    Group repair targets (finding, global index) so no two groups edit the same code.

    `sources` maps file -> content (tests pass it in); otherwise files are
    read from `project_root`. Groups come back worst-first.
    """
    sources = dict(sources or {})
    by_file: dict[str, list[tuple[Finding, int]]] = {}
    for finding, idx in targets:
        by_file.setdefault(finding.file, []).append((finding, idx))

    groups: list[RepairGroup] = []
    for file, items in by_file.items():
        if file not in sources:
            content = read_full_file(project_root, file) if project_root else None
            if content is not None:
                sources[file] = content
        source = sources.get(file)
        lines = source.splitlines() if source is not None else None

        spans = [edit_span(f, lines) for f, _ in items]
        regions = [_region(file, source, s) for s, _ in spans]

        # union-find over the findings of this file
        parent = list(range(len(items)))

        def find(i: int) -> int:
            while parent[i] != i:
                parent[i] = parent[parent[i]]
                i = parent[i]
            return i

        for i in range(len(items)):
            for j in range(i + 1, len(items)):
                (si, ei), (sj, ej) = spans[i], spans[j]
                near = max(si, sj) - min(ei, ej) <= CONFLICT_GAP
                same_function = regions[i] is not None and regions[i] == regions[j]
                if near or same_function:
                    parent[find(i)] = find(j)

        clusters: dict[int, list[int]] = {}
        for i in range(len(items)):
            clusters.setdefault(find(i), []).append(i)

        for members in clusters.values():
            ordered = sorted(((items[i][1], items[i][0]) for i in members), key=_sort_key)
            for k in range(0, len(ordered), MAX_GROUP):
                chunk = ordered[k:k + MAX_GROUP]
                chunk_spans = [spans[next(i for i in members if items[i][1] == idx)] for idx, _ in chunk]
                groups.append(RepairGroup(
                    file=file,
                    items=chunk,
                    start=min(s for s, _ in chunk_spans),
                    end=max(e for _, e in chunk_spans),
                ))

    groups.sort(key=lambda g: _sort_key(g.items[0]))
    return groups
