"""Finding caps: per file and per agent, but critical findings are never dropped."""

from app.models.agent_models import Finding, Severity
from app.validation import finding_filters

SETTINGS = {
    "min_confidence_threshold": 0.6,
    "max_findings_per_file": 3,
    "max_findings_per_agent": 10,
}


def _f(file: str, severity: Severity, confidence: float = 0.9, n: int = 0) -> Finding:
    return Finding(
        file=file, line=n + 1, severity=severity, category="security",
        title=f"{severity.value} {n}", explanation="", suggested_fix="",
        confidence=confidence, evidence="",
    )


def _filter(monkeypatch, findings):
    monkeypatch.setattr(finding_filters, "get_setting", lambda k, d=None: SETTINGS.get(k, d))
    return finding_filters.apply_post_parse_filters(findings, "security")


def test_criticals_survive_any_cap(monkeypatch):
    findings = [_f("a.py", Severity.CRITICAL, n=i) for i in range(15)]
    assert len(_filter(monkeypatch, findings)) == 15


def test_per_file_cap_spreads_findings(monkeypatch):
    findings = [_f("noisy.py", Severity.WARNING, n=i) for i in range(8)]
    findings += [_f("other.py", Severity.WARNING, n=i) for i in range(2)]
    kept = _filter(monkeypatch, findings)
    assert sum(f.file == "noisy.py" for f in kept) == 3
    assert sum(f.file == "other.py" for f in kept) == 2


def test_agent_cap_and_low_confidence(monkeypatch):
    findings = [_f(f"f{i}.py", Severity.INFO, n=i) for i in range(20)]
    findings.append(_f("x.py", Severity.WARNING, confidence=0.3))
    kept = _filter(monkeypatch, findings)
    assert len(kept) == 10
    assert all(f.confidence >= 0.6 for f in kept)
