"""
Pulse Eval — benchmark runner

Runs the review pipeline (context → architect → reviewers → validation + dedup,
no repair) over every case in eval/cases/ and reports precision / recall / F1
per agent, plus tokens and latency. Results are written to eval/results/.

Usage (from packages/orchestrator):
    python -m eval.run_eval                     # all cases (needs LLM_API_KEY)
    python -m eval.run_eval --dry-run           # validate cases only, no LLM calls
    python -m eval.run_eval --cases sec_        # only cases whose id contains "sec_"
    python -m eval.run_eval --min-f1 0.7        # exit 1 if overall F1 < 0.7 (for CI)

Case layout (eval/cases/<case_id>/):
    expected.json   {"description": "...", "expected": [{agent, file, line, categories}]}
                    an empty "expected" list = a clean case: every finding is a false positive
    after/          the code after the change (required)
    before/         the code before the change (optional; missing file = new file)
Line numbers in expected.json refer to the file in after/.
"""

from __future__ import annotations

import argparse
import re
import asyncio
import difflib
import hashlib
import json
import os
import subprocess
import sys
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

EVAL_DIR = Path(__file__).resolve().parent
CASES_DIR = EVAL_DIR / "cases"
RESULTS_DIR = EVAL_DIR / "results"
ORCH_ROOT = EVAL_DIR.parent

if str(ORCH_ROOT) not in sys.path:
    sys.path.insert(0, str(ORCH_ROOT))

from eval.scoring import CaseScore, Counts, Expected, Predicted, score_case  # noqa: E402

# In the provider's words, or in Pulse's (llm_client._in_plain_words)
_AUTH_ERROR = re.compile(r"\b401\b|invalid[_ ]api[_ ]key|authentication|key was refused", re.I)
_MODEL_ERROR = re.compile(r"does not offer the model", re.I)
# Spending caps and exhausted credit: every later call fails the same way.
_LIMIT_ERROR = re.compile(
    r"usage limits|spend(ing)? limit|credit balance is too low|insufficient[_ ]quota|exceeded your current quota|no credit left",
    re.I,
)


def _fatal_error(errors: list[str]) -> str | None:
    """'key', 'limit' or 'model' when every agent of a case failed for that reason, else None."""
    if not errors:
        return None
    if all(_AUTH_ERROR.search(e) for e in errors):
        return "key"
    if all(_LIMIT_ERROR.search(e) for e in errors):
        return "limit"
    if all(_MODEL_ERROR.search(e) for e in errors):
        return "model"
    return None


AGENT_PROMPT_KEYS = ["security", "performance", "code_quality", "repair"]
STATIC_ENABLED = True


# ─── Case loading ───

@dataclass
class Case:
    id: str
    description: str
    path: Path
    expected: list[Expected]
    diff: str
    changed_files: list[str]
    raw: dict[str, Any] = field(default_factory=dict)


def _read(path: Path) -> list[str]:
    return path.read_text(encoding="utf-8").splitlines(keepends=True)


def build_diff(before_dir: Path, after_dir: Path) -> tuple[str, list[str]]:
    """Build a git-style unified diff from before/ → after/."""
    parts: list[str] = []
    changed: list[str] = []
    after_files = sorted(p for p in after_dir.rglob("*") if p.is_file())
    for after_path in after_files:
        rel = after_path.relative_to(after_dir).as_posix()
        before_path = before_dir / rel
        old = _read(before_path) if before_path.is_file() else []
        new = _read(after_path)
        if old == new:
            continue
        fromfile = f"a/{rel}" if old else "/dev/null"
        body = list(difflib.unified_diff(old, new, fromfile=fromfile, tofile=f"b/{rel}", n=3))
        if not body:
            continue
        lines = [f"diff --git a/{rel} b/{rel}"]
        if not old:
            lines.append("new file mode 100644")
        lines.extend(line.rstrip("\n") for line in body)
        parts.append("\n".join(lines))
        changed.append(rel)
    return "\n".join(parts) + "\n", changed


SPLITS = ("tune", "report")


def load_cases(filter_text: str | None = None, split: str | None = None) -> list[Case]:
    """split: "tune" = cases we may look at while changing prompts; "report" = held out,
    only run to report results (never tune on them)."""
    cases: list[Case] = []
    for case_dir in sorted(p for p in CASES_DIR.iterdir() if p.is_dir()):
        if filter_text and filter_text not in case_dir.name:
            continue
        meta = json.loads((case_dir / "expected.json").read_text(encoding="utf-8"))
        if split and meta.get("split") != split:
            continue
        diff, changed = build_diff(case_dir / "before", case_dir / "after")
        cases.append(Case(
            id=case_dir.name,
            description=meta.get("description", ""),
            path=case_dir,
            expected=[Expected.from_dict(e) for e in meta.get("expected", [])],
            diff=diff,
            changed_files=changed,
            raw=meta,
        ))
    return cases


def validate_cases(cases: list[Case]) -> list[str]:
    """Check every case is well-formed and every expected finding is reachable."""
    from app.context.diff_parser import parse_diff
    from app.validation.finding_validator import AGENT_ALLOWED_CATEGORIES

    problems: list[str] = []
    for case in cases:
        if case.raw.get("split") not in SPLITS:
            problems.append(f"{case.id}: split must be one of {SPLITS}, got {case.raw.get('split')!r}")
        if not case.changed_files:
            problems.append(f"{case.id}: before/ and after/ are identical — empty diff")
            continue
        parsed = parse_diff(case.diff)
        for e in case.expected:
            if not any(e.file == f or f.endswith("/" + e.file) for f in case.changed_files):
                problems.append(f"{case.id}: expected file '{e.file}' is not in the diff")
            elif not parsed.line_in_diff(e.file, e.line, tolerance=0):
                problems.append(
                    f"{case.id}: {e.file}:{e.line} is outside the changed lines — "
                    "the validator would reject any finding there"
                )
            allowed = AGENT_ALLOWED_CATEGORIES.get(e.agent)
            if allowed is None:
                problems.append(f"{case.id}: unknown agent '{e.agent}'")
            elif not set(e.categories) & allowed:
                problems.append(
                    f"{case.id}: none of {e.categories} is allowed for agent '{e.agent}'"
                )
    return problems


# ─── Running the pipeline ───

@dataclass
class CaseRun:
    case: Case
    predicted: list[Predicted]
    raw_findings: int
    score: CaseScore
    tokens: int
    seconds: float
    agents_run: list[str]
    errors: list[str]
    label: str = ""
    static_auto: int = 0
    static_hints: int = 0


async def run_case(case: Case) -> CaseRun:
    from app.graph.builder import (
        architect_node, dedup_node, performance_node, prepare_context_node,
        quality_node, security_node,
    )

    node_for = {"security": security_node, "performance": performance_node, "quality": quality_node}
    start = time.time()

    state: dict[str, Any] = {
        "diff": case.diff,
        "changed_files": list(case.changed_files),
        "project_root": str(case.path / "after"),
    }
    state.update(await prepare_context_node(state))  # type: ignore[arg-type]
    state.update(await architect_node(state))  # type: ignore[arg-type]
    agents_run = list(state.get("active_agents") or [])

    outs = await asyncio.gather(*(node_for[a](state) for a in agents_run))  # type: ignore[arg-type]
    raw_results = [o["results"][0] for o in outs]
    state["results"] = raw_results
    final = (await dedup_node(state))["results"]  # type: ignore[arg-type]

    predicted = [
        Predicted(
            agent=r.agent_name, file=f.file, line=f.line, category=f.category,
            severity=f.severity.value, title=f.title, also_categories=list(f.also_categories),
        )
        for r in final for f in r.findings
    ]
    return CaseRun(
        case=case,
        predicted=predicted,
        raw_findings=sum(len(r.findings) for r in raw_results),
        score=score_case(case.expected, predicted),
        tokens=sum(r.token_usage.total_tokens for r in raw_results if r.token_usage),
        seconds=round(time.time() - start, 2),
        agents_run=agents_run,
        errors=[r.error for r in raw_results if r.error],
        static_auto=sum(1 for f in state.get("static_findings") or [] if f["auto_report"]),
        static_hints=sum(1 for f in state.get("static_findings") or [] if not f["auto_report"]),
    )


# ─── Reporting ───

def _prompt_hashes() -> dict[str, str]:
    from app.utils.prompts import get_prompt_path
    hashes = {}
    for key in AGENT_PROMPT_KEYS:
        path = get_prompt_path(key)
        if path.exists():
            hashes[key] = hashlib.sha256(path.read_bytes()).hexdigest()[:12]
    return hashes


def _git_commit() -> str:
    try:
        return subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"], cwd=ORCH_ROOT,
            capture_output=True, text=True, timeout=5,
        ).stdout.strip()
    except Exception:
        return ""


def _fmt(c: Counts) -> str:
    return (f"P {c.precision:5.2f}  R {c.recall:5.2f}  F1 {c.f1:5.2f}   "
            f"(tp {c.tp}, fp {c.fp}, fn {c.fn})")


def report(runs: list[CaseRun], out_path: Path) -> Counts:
    from app.config import settings
    from app.integrations.llm_client import llm_client

    overall = Counts()
    by_agent: dict[str, Counts] = {}
    for run in runs:
        overall.add(run.score.overall)
        for agent, counts in run.score.by_agent.items():
            by_agent.setdefault(agent, Counts()).add(counts)

    print("\n" + "=" * 78)
    print("  PULSE EVAL")
    print("=" * 78)
    for run in runs:
        s = run.score.overall
        flag = "OK  " if s.fp == 0 and s.fn == 0 else "MISS"
        print(f"  [{flag}] {(run.label or run.case.id):32s} tp {s.tp} fp {s.fp} fn {s.fn}  "
              f"{run.seconds:5.1f}s {run.tokens:6d} tok  agents={','.join(run.agents_run) or '-'}"
              + (f"  static={run.static_auto}+{run.static_hints}h" if STATIC_ENABLED else ""))
        for e in run.score.false_negatives:
            print(f"         missed   {e.agent:12s} {e.file}:{e.line} {e.categories}")
        for p in run.score.false_positives:
            print(f"         extra    {p.agent:12s} {p.file}:{p.line} [{p.category}] {p.title}")
        for err in run.errors:
            print(f"         ERROR    {err}")
    print("-" * 78)
    for agent in sorted(by_agent):
        print(f"  {agent:14s} {_fmt(by_agent[agent])}")
    print(f"  {'OVERALL':14s} {_fmt(overall)}   static analysis: {'on' if STATIC_ENABLED else 'off'}")
    total_tokens = sum(r.tokens for r in runs)
    agent_errors = sum(len(r.errors) for r in runs)
    agent_calls = sum(len(r.agents_run) for r in runs)
    if agent_errors:
        print(f"  WARNING: {agent_errors}/{agent_calls} agent calls failed (see ERROR lines). "
              "Scores are NOT comparable to a clean run.")
    total_secs = sum(r.seconds for r in runs)
    print(f"  tokens {total_tokens}   wall time (sum of cases) {total_secs:.1f}s")
    print("=" * 78)

    report_data = {
        "timestamp": datetime.now().isoformat(timespec="seconds"),
        "git_commit": _git_commit(),
        "provider": settings.llm_provider,
        "model": llm_client.resolve_model(settings.llm_provider.lower(), None),
        "prompt_sha256": _prompt_hashes(),
        "static_analysis": STATIC_ENABLED,
        "overall": overall.as_dict(),
        "by_agent": {a: c.as_dict() for a, c in sorted(by_agent.items())},
        "total_tokens": total_tokens,
        "agent_errors": agent_errors,
        "agent_calls": agent_calls,
        "valid": agent_errors == 0,
        "cases": [
            {
                "id": r.label or r.case.id,
                "agents_run": r.agents_run,
                "seconds": r.seconds,
                "tokens": r.tokens,
                "raw_findings": r.raw_findings,
                "final_findings": len(r.predicted),
                "score": r.score.overall.as_dict(),
                "missed": [e.__dict__ for e in r.score.false_negatives],
                "false_positives": [p.__dict__ for p in r.score.false_positives],
                "errors": r.errors,
                "static_auto": r.static_auto,
                "static_hints": r.static_hints,
            }
            for r in runs
        ],
    }
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(report_data, indent=2), encoding="utf-8")
    print(f"  report → {out_path}")
    return overall


async def main_async(args: argparse.Namespace) -> int:
    cases = load_cases(args.cases, args.split)
    if not cases:
        print("No cases found.")
        return 1

    problems = validate_cases(cases)
    if problems:
        print("Case problems:")
        for p in problems:
            print("  - " + p)
        return 1
    print(f"{len(cases)} case(s) valid, "
          f"{sum(len(c.expected) for c in cases)} expected finding(s), "
          f"{sum(1 for c in cases if not c.expected)} clean case(s), "
          f"split: {sum(c.raw.get('split') == 'tune' for c in cases)} tune / "
          f"{sum(c.raw.get('split') == 'report' for c in cases)} report.")
    if args.dry_run:
        return 0

    from app.config import settings
    if not settings.llm_api_key:
        print("LLM_API_KEY is not set — run `pulse init` or export it (use --dry-run to only validate cases).")
        return 1
    from app.integrations.llm_client import DEFAULT_MODELS
    model = settings.llm_model or DEFAULT_MODELS.get(settings.llm_provider, "?")
    print(f"Provider: {settings.llm_provider}, model: {model} "
          "(change with --provider / --model or LLM_PROVIDER / LLM_MODEL)")

    if args.no_static:
        import app.graph.builder as builder
        real_get_setting = builder.get_setting
        builder.get_setting = lambda key, default=None: (
            False if key == "static_analysis" else real_get_setting(key, default)
        )
    global STATIC_ENABLED
    STATIC_ENABLED = not args.no_static

    sem = asyncio.Semaphore(args.concurrency)

    rejected: list[tuple[str, str]] = []  # (key, limit or model, first error)

    async def guarded(case: Case) -> CaseRun | None:
        async with sem:
            if rejected:  # key refused or limit reached: every later case would fail the same way
                return None
            print(f"  running {case.id}...")
            run = await run_case(case)
            if len(run.errors) == len(run.agents_run) and (kind := _fatal_error(run.errors)):
                rejected.append((kind, run.errors[0]))
            return run

    runs: list[CaseRun] = []
    for i in range(args.repeat):
        if args.repeat > 1:
            print(f"  -- repeat {i + 1}/{args.repeat}")
        batch = [b for b in await asyncio.gather(*(guarded(c) for c in cases)) if b is not None]
        if rejected:
            kind, message = rejected[0]
            if kind == "key":
                print(f"\nStopped: the {settings.llm_provider} API rejected the key.\n"
                      f"  {message[:200]}\n"
                      "  Check that the key belongs to this provider (--provider anthropic|openai|groq).")
            elif kind == "model":
                print(f"\nStopped: the model can't be used.\n  {message[:200]}\n  Name another one with --model.")
            else:
                print(f"\nStopped: the {settings.llm_provider} account has reached its usage limit.\n"
                      f"  {message[:200]}\n"
                      "  Raise the limit in the provider's console, or wait until it resets.")
            if not runs:
                print("  No result was saved.")
                return 1
            # Keep the repeats that finished cleanly; drop the one that was cut off.
            print(f"  Saving only the {i} complete repeat(s); repeat {i + 1} was cut off.")
            report(list(runs), Path(args.out) if args.out else RESULTS_DIR / f"{datetime.now():%Y%m%d-%H%M%S}.json")
            return 1
        if args.repeat > 1:
            for run in batch:
                run.label = f"{run.case.id}#{i + 1}"
        runs.extend(batch)
    out = Path(args.out) if args.out else RESULTS_DIR / f"{datetime.now():%Y%m%d-%H%M%S}.json"
    overall = report(list(runs), out)

    if args.min_f1 is not None and any(r.errors for r in runs):
        print("  FAIL: agent calls failed, so the score can't be trusted")
        return 1
    if args.min_f1 is not None and overall.f1 < args.min_f1:
        print(f"  FAIL: overall F1 {overall.f1:.2f} < --min-f1 {args.min_f1}")
        return 1
    return 0


def main() -> None:
    parser = argparse.ArgumentParser(description="Run the Pulse agent benchmark.")
    parser.add_argument("--cases", help="only run cases whose id contains this text")
    parser.add_argument("--provider", choices=["anthropic", "openai", "groq"],
                        help="LLM provider (overrides LLM_PROVIDER, .pulse/config.json and .env)")
    parser.add_argument("--model", help="model id (default: the provider's default model)")
    parser.add_argument("--split", choices=SPLITS,
                        help="only tune cases (for prompt work) or only held-out report cases")
    parser.add_argument("--dry-run", action="store_true", help="validate cases without calling the LLM")
    parser.add_argument("--concurrency", type=int, default=2, help="cases run in parallel (default 2)")
    parser.add_argument("--out", help="report path (default eval/results/<timestamp>.json)")
    parser.add_argument("--min-f1", type=float, help="exit 1 if overall F1 is below this")
    parser.add_argument("--repeat", type=int, default=1,
                        help="run every case N times and sum the counts (LLM output varies)")
    parser.add_argument("--no-static", action="store_true",
                        help="disable the static-analysis stage (to measure what it adds)")
    parser.add_argument("--use-cache", action="store_true",
                        help="allow cached LLM replies (off by default so repeats measure real variation)")
    args = parser.parse_args()
    # Set before app.config is imported: environment variables win over .env
    if args.provider:
        os.environ["LLM_PROVIDER"] = args.provider
    if args.model:
        os.environ["LLM_MODEL"] = args.model
    if not args.use_cache:
        os.environ["PULSE_LLM_CACHE"] = "0"
    # Windows consoles default to cp1252 and choke on arrows/dashes in output
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    sys.exit(asyncio.run(main_async(args)))


if __name__ == "__main__":
    main()
