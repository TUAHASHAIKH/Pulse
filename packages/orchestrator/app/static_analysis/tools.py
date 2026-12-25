"""
Static analysis — tool runners and rule mappings.

Each runner returns (findings, ran) where `ran` is False when the tool is not
available, so the report can say what was skipped. Runners never raise: a
broken tool must not break a review.

  ruff    Python lint/bugs/perf/complexity   bundled via requirements.txt
  bandit  Python security                    bundled via requirements.txt
  eslint  JS/TS, only if the user's project has it installed AND configured
  syntax  Python ast / JSON / `node --check`  (app.context.syntax_checker)
"""

from __future__ import annotations

import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

from app.context.syntax_checker import check_syntax_for_file
from app.models.agent_models import Severity
from app.static_analysis.models import StaticFinding
from app.utils.logger import setup_logger

logger = setup_logger("pulse.static.tools")

TOOL_TIMEOUT = 60  # seconds per tool invocation

PY_EXTS = {".py"}
JS_EXTS = {".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx", ".mts", ".cts"}


# eslint.config.js is code of the reviewed project, so it must not get to see these
KEYS = {"LLM_API_KEY", "GITHUB_TOKEN", "GITHUB_WEBHOOK_SECRET"}


def _run(cmd: list[str], cwd: Path) -> subprocess.CompletedProcess[str] | None:
    try:
        return subprocess.run(
            cmd, cwd=str(cwd), capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=TOOL_TIMEOUT,
            env={name: value for name, value in os.environ.items() if name.upper() not in KEYS},
        )
    except (OSError, subprocess.TimeoutExpired) as e:
        logger.warning(f"{cmd[0:3]} failed to run: {e}")
        return None


def _args(files: list[Path], root: Path) -> list[str]:
    """Short names: Windows allows 32,000 characters in a command. "./" because a name can begin with "-"."""
    return [f"./{f.relative_to(root).as_posix()}" for f in files]


def _rel(path_str: str, root: Path) -> str:
    try:
        return (root / path_str).resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        return Path(path_str).as_posix()


def _module_available(name: str) -> bool:
    return importlib.util.find_spec(name) is not None


# ─── ruff ───

RUFF_SELECT = "E9,F,B,PERF,C901"

# rule prefix → (agent, category, severity, auto_report, confidence)
RUFF_RULES: list[tuple[str, tuple[str, str, Severity, bool, float]]] = [
    ("F821", ("code_quality", "bug", Severity.WARNING, True, 0.95)),        # undefined name
    ("F822", ("code_quality", "bug", Severity.WARNING, True, 0.9)),         # undefined in __all__
    ("F823", ("code_quality", "bug", Severity.WARNING, True, 0.9)),         # local used before assignment
    ("F63", ("code_quality", "bug", Severity.WARNING, False, 0.8)),         # bad comparisons (is "str")
    ("F7", ("code_quality", "bug", Severity.WARNING, False, 0.8)),          # break/return outside loop/fn
    ("F401", ("code_quality", "dead-code", Severity.INFO, False, 0.7)),
    ("F841", ("code_quality", "dead-code", Severity.INFO, False, 0.7)),
    ("F811", ("code_quality", "dead-code", Severity.INFO, False, 0.7)),
    ("F", ("code_quality", "anti-pattern", Severity.INFO, False, 0.65)),
    ("B", ("code_quality", "anti-pattern", Severity.WARNING, False, 0.7)),
    ("PERF", ("performance", "inefficient-loop", Severity.INFO, False, 0.7)),
    ("C901", ("code_quality", "complexity", Severity.INFO, False, 0.7)),
]


def _ruff_mapping(code: str | None) -> tuple[str, str, Severity, bool, float]:
    if not code or code == "invalid-syntax" or code.startswith("E9"):
        return "code_quality", "syntax-error", Severity.CRITICAL, True, 0.99
    for prefix, mapping in RUFF_RULES:
        if code.startswith(prefix):
            return mapping
    return "code_quality", "anti-pattern", Severity.INFO, False, 0.6


def run_ruff(files: list[Path], root: Path) -> tuple[list[StaticFinding], bool]:
    if not files or not _module_available("ruff"):
        return [], False
    proc = _run(
        [sys.executable, "-m", "ruff", "check", "--isolated", "--no-cache", "--exit-zero",
         "--select", RUFF_SELECT, "--output-format", "json", *_args(files, root)],
        root,
    )
    if proc is None:
        return [], False
    try:
        items = json.loads(proc.stdout or "[]")
    except json.JSONDecodeError:
        logger.warning(f"ruff returned non-JSON output: {proc.stderr[:200]}")
        return [], False

    findings = []
    for item in items:
        code = item.get("code")
        agent, category, severity, auto, conf = _ruff_mapping(code)
        findings.append(StaticFinding(
            tool="ruff", rule_id=code or "invalid-syntax", agent=agent, category=category,
            severity=severity, confidence=conf,
            file=_rel(item.get("filename", ""), root),
            line=int((item.get("location") or {}).get("row") or 0),
            message=item.get("message", ""), auto_report=auto,
        ))
    return findings, True


# ─── bandit ───

BANDIT_CATEGORIES: dict[str, str] = {
    "B608": "sql-injection",
    **{t: "command-injection" for t in ("B602", "B603", "B604", "B605", "B606", "B607", "B609")},
    "B102": "code-injection", "B307": "code-injection",
    **{t: "hardcoded-secret" for t in ("B105", "B106", "B107")},
    **{t: "unsafe-deserialization" for t in ("B301", "B302", "B403", "B506", "B614")},
    "B201": "info-disclosure",
    # md5/sha1 and weak ciphers: the same name the Security Agent uses
    **{t: "weak-crypto" for t in ("B303", "B304", "B305", "B324", "B413")},
    "B501": "security", "B502": "security", "B503": "security", "B504": "security",
}
# Too noisy for review hints
BANDIT_SKIP = {"B101", "B110", "B112", "B311", "B404"}

BANDIT_SEVERITY = {"HIGH": Severity.CRITICAL, "MEDIUM": Severity.WARNING, "LOW": Severity.INFO}
BANDIT_CONFIDENCE = {"HIGH": 0.9, "MEDIUM": 0.7, "LOW": 0.5}


def run_bandit(files: list[Path], root: Path) -> tuple[list[StaticFinding], bool]:
    if not files or not _module_available("bandit"):
        return [], False
    proc = _run([sys.executable, "-m", "bandit", "-f", "json", "-q", *_args(files, root)], root)
    if proc is None:
        return [], False
    try:
        data = json.loads(proc.stdout or "{}")
    except json.JSONDecodeError:
        logger.warning(f"bandit returned non-JSON output: {proc.stderr[:200]}")
        return [], False

    findings = []
    for r in data.get("results", []):
        test_id = r.get("test_id", "")
        if test_id in BANDIT_SKIP:
            continue
        sev_raw, conf_raw = r.get("issue_severity", "LOW"), r.get("issue_confidence", "LOW")
        findings.append(StaticFinding(
            tool="bandit", rule_id=test_id, agent="security",
            category=BANDIT_CATEGORIES.get(test_id, "security"),
            severity=BANDIT_SEVERITY.get(sev_raw, Severity.INFO),
            confidence=BANDIT_CONFIDENCE.get(conf_raw, 0.5),
            file=_rel(r.get("filename", ""), root),
            line=int(r.get("line_number") or 0),
            message=r.get("issue_text", ""),
            auto_report=(sev_raw == "HIGH" and conf_raw == "HIGH"),
        ))
    return findings, True


# ─── eslint (user's own install + config only) ───

ESLINT_CONFIGS = (
    "eslint.config.js", "eslint.config.mjs", "eslint.config.cjs", "eslint.config.ts",
    ".eslintrc", ".eslintrc.js", ".eslintrc.cjs", ".eslintrc.json", ".eslintrc.yml", ".eslintrc.yaml",
)
ESLINT_SECURITY_RULES = {"no-eval", "no-implied-eval", "no-new-func"}
# ESLint also says these about healthy code, when it isn't set up for React, TypeScript or
# modern JavaScript. Mistakes in JavaScript are found by run_syntax, and TypeScript's own
# parser is clearer: "'}' expected."
ESLINT_SETUP = re.compile(
    r"unexpected (token|keyword|reserved)|is reserved|sourceType|parserOptions|tsconfig|cannot (read|find)|babel", re.I)


def _eslint_entry(root: Path) -> Path | None:
    entry = root / "node_modules" / "eslint" / "bin" / "eslint.js"
    if not entry.is_file():
        return None
    has_config = any((root / c).is_file() for c in ESLINT_CONFIGS)
    if not has_config:
        pkg = root / "package.json"
        try:
            has_config = pkg.is_file() and "eslintConfig" in json.loads(pkg.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            has_config = False
    return entry if has_config else None


def run_eslint(files: list[Path], root: Path) -> tuple[list[StaticFinding], bool]:
    node = shutil.which("node")
    entry = _eslint_entry(root)
    if not files or not node or not entry:
        return [], False
    proc = _run([node, str(entry), "--format", "json", *_args(files, root)], root)
    if proc is None:
        return [], False
    try:
        reports = json.loads(proc.stdout or "[]")
    except json.JSONDecodeError:
        logger.warning(f"eslint returned non-JSON output: {proc.stderr[:200]}")
        return [], False

    findings = []
    for report in reports:
        rel = _rel(report.get("filePath", ""), root)
        for msg in report.get("messages", []):
            rule = msg.get("ruleId") or ""
            if msg.get("fatal") and ESLINT_SETUP.search(msg.get("message", "")):
                logger.info(f"eslint can't read {rel}: {msg['message']}")
                continue
            if msg.get("fatal"):
                agent, category, severity, auto, conf = "code_quality", "syntax-error", Severity.CRITICAL, True, 0.97
            elif rule in ESLINT_SECURITY_RULES:
                agent, category, severity, auto, conf = "security", "code-injection", Severity.WARNING, False, 0.75
            elif rule in ("no-unused-vars", "@typescript-eslint/no-unused-vars", "no-unreachable"):
                agent, category, severity, auto, conf = "code_quality", "dead-code", Severity.INFO, False, 0.7
            else:
                sev = Severity.WARNING if msg.get("severity") == 2 else Severity.INFO
                agent, category, severity, auto, conf = "code_quality", "anti-pattern", sev, False, 0.65
            findings.append(StaticFinding(
                tool="eslint", rule_id=rule or "parse-error", agent=agent, category=category,
                severity=severity, confidence=conf, file=rel,
                line=int(msg.get("line") or 0), message=msg.get("message", ""), auto_report=auto,
            ))
    return findings, True


# ─── parser syntax checks ───

def run_syntax(rel_path: str, content: str) -> list[StaticFinding]:
    """
    Errors from real parsers (Python, JSON, `node --check`) are auto-reported.
    A guess, for example by counting brackets in TypeScript, is only a hint.
    """
    return [
        StaticFinding(
            tool="syntax", rule_id=issue.error_type or "SyntaxError", agent="code_quality",
            category="syntax-error",
            severity=Severity.CRITICAL if issue.certain else Severity.WARNING,
            confidence=0.98 if issue.certain else 0.6,
            file=rel_path, line=issue.line, message=issue.message,
            evidence=issue.evidence, auto_report=issue.certain,
        )
        for issue in check_syntax_for_file(content, rel_path)
    ]
