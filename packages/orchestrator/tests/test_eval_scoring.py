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


def test_the_run_also_stops_at_the_errors_pulse_says_in_plain_words():
    """Otherwise a refused key fails every case, one after the other, and gives a score of 0."""
    from app.integrations.llm_client import _in_plain_words
    from eval.run_eval import _fatal_error

    def said(status, text):
        return _in_plain_words(type("ProviderError", (Exception,), {"status_code": status})(text), "anthropic", "a-model")

    assert _fatal_error([said(401, "invalid x-api-key")] * 3) == "key"
    assert _fatal_error([said(400, "Your credit balance is too low to access the Anthropic API")] * 3) == "limit"
    assert _fatal_error([said(404, "model: a-model")] * 3) == "model"


def test_fatal_errors_stop_the_run():
    from eval.run_eval import _fatal_error
    limit = ("Security Agent failed: Error code: 400 - {'type': 'invalid_request_error', 'message': "
             "'You have reached your specified API usage limits. You will regain access on 2027-01-01'}")
    key = "Code_Quality Agent failed: Error code: 401 - invalid x-api-key"
    assert _fatal_error([limit, limit, limit]) == "limit"
    assert _fatal_error([key, key]) == "key"
    assert _fatal_error([limit, "reply has no 'findings' list"]) is None
    assert _fatal_error([]) is None


def test_category_of_a_merged_copy_counts():
    """Pilot 15 Dec: the missing await was kept as security/missing-validation; code quality had said 'bug'."""
    expected = [Expected(agent="code_quality", file="src/services/transfer.ts", line=9, categories=["bug", "logic-error"])]
    merged = Predicted(agent="security", file="src/services/transfer.ts", line=10,
                       category="missing-validation", also_categories=["bug"])
    s = score_case(expected, [merged])
    assert (s.overall.tp, s.overall.fp, s.overall.fn) == (1, 0, 0)


def test_unrelated_merged_category_does_not_count():
    expected = [Expected(agent="code_quality", file="src/services/transfer.ts", line=9, categories=["bug"])]
    merged = Predicted(agent="security", file="src/services/transfer.ts", line=10,
                       category="missing-validation", also_categories=["error-handling"])
    s = score_case(expected, [merged])
    assert (s.overall.tp, s.overall.fp, s.overall.fn) == (0, 1, 1)
