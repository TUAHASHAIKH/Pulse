"""
Pulse Eval — scoring

Matches predicted findings against a case's expected findings and computes
precision / recall / F1 overall, per agent and per case.

A prediction matches an expectation when:
  - the file matches (exact path, or same basename), AND
  - |predicted line - expected line| <= expected.line_tolerance (default 3), AND
  - the predicted category is one of expected.categories, or a category
    that a copy merged into it by dedup used (Finding.also_categories)
Each expectation can be matched at most once (greedy, closest line first).
Unmatched predictions are false positives; unmatched expectations are false negatives.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

DEFAULT_LINE_TOLERANCE = 3


@dataclass
class Expected:
    agent: str
    file: str
    line: int
    categories: list[str]
    line_tolerance: int = DEFAULT_LINE_TOLERANCE
    note: str = ""

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "Expected":
        cats = d.get("categories") or [d["category"]]
        return cls(
            agent=d["agent"],
            file=d["file"],
            line=int(d["line"]),
            categories=[c.lower() for c in cats],
            line_tolerance=int(d.get("line_tolerance", DEFAULT_LINE_TOLERANCE)),
            note=d.get("note", ""),
        )


@dataclass
class Predicted:
    agent: str
    file: str
    line: int
    category: str
    severity: str = ""
    title: str = ""
    also_categories: list[str] = field(default_factory=list)


@dataclass
class Counts:
    tp: int = 0
    fp: int = 0
    fn: int = 0

    def add(self, other: "Counts") -> None:
        self.tp += other.tp
        self.fp += other.fp
        self.fn += other.fn

    @property
    def precision(self) -> float:
        return self.tp / (self.tp + self.fp) if (self.tp + self.fp) else 1.0

    @property
    def recall(self) -> float:
        return self.tp / (self.tp + self.fn) if (self.tp + self.fn) else 1.0

    @property
    def f1(self) -> float:
        p, r = self.precision, self.recall
        return 2 * p * r / (p + r) if (p + r) else 0.0

    def as_dict(self) -> dict[str, float | int]:
        return {
            "tp": self.tp, "fp": self.fp, "fn": self.fn,
            "precision": round(self.precision, 3),
            "recall": round(self.recall, 3),
            "f1": round(self.f1, 3),
        }


@dataclass
class CaseScore:
    overall: Counts = field(default_factory=Counts)
    by_agent: dict[str, Counts] = field(default_factory=dict)
    matched: list[tuple[Expected, Predicted]] = field(default_factory=list)
    false_positives: list[Predicted] = field(default_factory=list)
    false_negatives: list[Expected] = field(default_factory=list)


def _same_file(a: str, b: str) -> bool:
    a, b = a.replace("\\", "/").strip("/"), b.replace("\\", "/").strip("/")
    return a == b or a.endswith("/" + b) or b.endswith("/" + a) or a.rsplit("/", 1)[-1] == b.rsplit("/", 1)[-1]


def _matches(e: Expected, p: Predicted) -> bool:
    return (
        _same_file(e.file, p.file)
        and abs(e.line - p.line) <= e.line_tolerance
        and any(c.lower() in e.categories for c in [p.category, *p.also_categories])
    )


def score_case(expected: list[Expected], predicted: list[Predicted]) -> CaseScore:
    score = CaseScore()
    remaining = list(expected)

    for p in predicted:
        candidates = [e for e in remaining if _matches(e, p)]
        agent_counts = score.by_agent.setdefault(p.agent, Counts())
        if candidates:
            best = min(candidates, key=lambda e: abs(e.line - p.line))
            remaining.remove(best)
            score.matched.append((best, p))
            score.overall.tp += 1
            # Credit the expected agent — a correct finding from a different
            # agent still counts for the system, and for the agent that found it.
            agent_counts.tp += 1
        else:
            score.false_positives.append(p)
            score.overall.fp += 1
            agent_counts.fp += 1

    for e in remaining:
        score.false_negatives.append(e)
        score.overall.fn += 1
        score.by_agent.setdefault(e.agent, Counts()).fn += 1

    return score
