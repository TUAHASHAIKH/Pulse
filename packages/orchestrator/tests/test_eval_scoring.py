"""Eval harness: scoring maths and the seed cases themselves."""

from eval.run_eval import load_cases, validate_cases
from eval.scoring import Expected, Predicted, score_case


def _e(line=10, cats=("sql-injection",)):
    return Expected(agent="security", file="app/users.py", line=line, categories=list(cats))


def _p(line=10, cat="sql-injection", file="app/users.py", agent="security"):
    return Predicted(agent=agent, file=file, line=line, category=cat)


def test_match_within_tolerance_and_basename():
    s = score_case([_e(10)], [_p(12, file="users.py")])
    assert (s.overall.tp, s.overall.fp, s.overall.fn) == (1, 0, 0)


def test_wrong_category_is_fp_and_fn():
    s = score_case([_e(10)], [_p(10, cat="xss")])
    assert (s.overall.tp, s.overall.fp, s.overall.fn) == (0, 1, 1)


def test_duplicate_prediction_counts_once():
    s = score_case([_e(10)], [_p(10), _p(11)])
    assert (s.overall.tp, s.overall.fp) == (1, 1)
    assert s.overall.precision == 0.5 and s.overall.recall == 1.0


def test_clean_case_any_finding_is_fp():
    s = score_case([], [_p(3)])
    assert (s.overall.tp, s.overall.fp, s.overall.fn) == (0, 1, 0)
    assert s.overall.precision == 0.0


def test_seed_cases_are_valid():
    cases = load_cases()
    assert len(cases) >= 10
    assert validate_cases(cases) == []


def test_pilot_has_40_cases_split_into_tune_and_report():
    cases = load_cases()
    kinds = {}
    for c in cases:
        kinds[c.id.split("_")[0]] = kinds.get(c.id.split("_")[0], 0) + 1
    assert kinds == {"sec": 14, "perf": 8, "logic": 8, "quality": 4, "clean": 6}
    assert len(load_cases(split="tune")) == 13 and len(load_cases(split="report")) == 27
