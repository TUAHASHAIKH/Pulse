# Pulse Eval — agent benchmark

Measures how well the review agents find real bugs (**recall**) without
inventing fake ones (**precision**). Run it after every prompt, model or
pipeline change and compare reports.

## Run

From `packages/orchestrator` (uses the same `.pulse/config.json` / `LLM_API_KEY` as Pulse):

```bash
python -m eval.run_eval --dry-run        # check cases are well-formed (no LLM calls)
python -m eval.run_eval                  # run all cases
python -m eval.run_eval --cases sec_     # only security cases
python -m eval.run_eval --min-f1 0.7     # exit 1 below this F1 (for CI)
python -m eval.run_eval --no-static      # same cases without the static-analysis stage
python -m eval.run_eval --repeat 3       # LLM output varies: sum counts over 3 runs
python -m eval.run_eval --split report --repeat 3   # the held-out result to report
python -m eval.run_eval --provider anthropic  # pick the provider; .env may set another one
```

## Tune and report split

Every case has `"split": "tune"` or `"split": "report"` in `expected.json`.

- **tune** (13 cases): the seed cases, used while improving prompts and filters.
  Look at these as much as you like.
- **report** (27 cases): held out. Run them only to report a result. Never change a
  prompt because of what a report case did, or the result stops being fair. If you
  must learn from one, move it to `tune` and write a new report case.

Compare a normal run with `--no-static` to see what the deterministic tools
(ruff, Bandit, secrets, parsers) add. Each case line shows `static=A+Bh`:
A findings guaranteed by the tools, B hints passed to the agents.

Or from the repo root: `npm run eval:orchestrator`.

What runs: `prepare_context → architect → reviewers → validation + dedup`
(the real pipeline, with repair skipped). Each run writes
`eval/results/<timestamp>.json` with the model, a hash of every prompt,
the git commit, per-agent precision/recall/F1, tokens and latency.
Results are gitignored; copy a report somewhere permanent to keep it as a baseline.

## Add a case

```
eval/cases/<case_id>/
  expected.json
  before/<path>     # optional — the file before the change (missing = new file)
  after/<path>      # the file after the change
```

```json
{
  "description": "f-string SQL query built from a function argument",
  "expected": [
    {"agent": "security", "file": "app/users.py", "line": 18,
     "categories": ["sql-injection", "missing-validation"]}
  ]
}
```

- `line` is the line in the **after** file. Optional `line_tolerance` (default 3).
- `categories` lists every category that counts as correct; they must be
  categories the agent is allowed to report (see `AGENT_ALLOWED_CATEGORIES`).
- `"expected": []` makes a **clean case**: any finding is a false positive.
  Keep plenty of these — they measure noise.
- Run `--dry-run` after adding a case: it checks each expected line is
  inside the diff, so the validator could accept a finding there.

Name cases `sec_*`, `perf_*`, `logic_*`, `quality_*`, `clean_*`. Logic bugs belong to the
`code_quality` agent (categories `bug`, `logic-error`). New cases go in the `report` split.

## Scoring

A finding matches an expected one when the file matches, the line is within
tolerance and the category is listed. Each expected finding matches once.
Unmatched findings are false positives; unmatched expected findings are misses.

## Growing the benchmark

The seed cases are small and obvious. To make the numbers meaningful, add:
- real bug-fix commits from public repos (take the parent → buggy version as `after/`)
- samples from OWASP Benchmark, CVEfixes, Juliet
- more clean refactors, especially ones that *look* risky but are safe
- multi-file diffs, large diffs, and other languages
