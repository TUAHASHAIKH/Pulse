"""Enclosing-function context shown to agents around each change."""

import time

from app.context.context_builder import build_review_context
from app.context.enclosing import MAX_REGION_LINES, build_enclosing_context, enclosing_regions

PY = '''import os


def handler(request):
    name = request.args["name"]
    path = os.path.join("/data", name)
    log(path)
    return open(path).read()


def other():
    return 1
'''

JS = '''const fs = require("fs");

function handler(req, res) {
  const name = req.query.name;
  const file = "/data/" + name;
  if (name) {
    res.send(fs.readFileSync(file));
  }
}

module.exports = handler;
'''


def test_python_change_shows_whole_function():
    # only the return line (8) changed; the source of `path` is on line 6
    assert enclosing_regions("h.py", PY, [8]) == [(4, 8)]


def test_js_change_shows_whole_function_not_the_if_block():
    assert enclosing_regions("h.js", JS, [7]) == [(3, 9)]


def test_fully_added_region_is_skipped():
    added = list(range(4, 9))  # the whole function is new — the diff already shows it
    assert enclosing_regions("h.py", PY, added) == []


def test_large_function_is_trimmed_around_change():
    body = "\n".join(f"    x{i} = {i}" for i in range(200))
    src = f"def big():\n{body}\n    return x0\n"
    (s, e), = enclosing_regions("b.py", src, [100])
    assert e - s + 1 <= MAX_REGION_LINES and s <= 100 <= e


def test_rendered_with_line_numbers_and_markers():
    out = build_enclosing_context({"h.py": PY}, {"h.py": [8]})
    assert "## Surrounding Code" in out
    assert "    6  " in out and "    8+ " in out


def test_disk_version_mismatch_gives_no_surrounding_code(tmp_path):
    (tmp_path / "h.py").write_text(PY.replace("log(path)", "audit(path)"), encoding="utf-8")
    diff = (
        "diff --git a/h.py b/h.py\n--- a/h.py\n+++ b/h.py\n"
        "@@ -5,3 +5,3 @@\n"
        "     name = request.args[\"name\"]\n"
        "     path = os.path.join(\"/data\", name)\n"
        "-    print(path)\n"
        "+    log(path)\n"
    )
    ctx, _, _ = build_review_context(diff, ["h.py"], str(tmp_path))
    assert "Surrounding Code" not in ctx


def test_a_large_change_is_quick():
    """A 1,200-line TypeScript file took 7 seconds, and the dashboard stood still meanwhile."""
    source = []
    for f in range(60):
        source.append(f"export async function handler{f}(request, response) {{")
        source += [f'        const value{n} = await repository.find(request.params.id, {{ include: ["items"], limit: {n} }});' for n in range(18)]
        source.append("}")
    start = time.perf_counter()
    regions = enclosing_regions("a.ts", "\n".join(source), list(range(2, len(source), 2)))
    assert time.perf_counter() - start < 1 and regions == [(1, 1200)]


def test_one_long_block_does_not_hide_the_other_files():
    long = "def f():\n" + "".join(f"    x{n} = '{'a' * 200}'\n" for n in range(70))
    context = build_enclosing_context({"long.py": long, "short.py": PY}, {"long.py": [30], "short.py": [6]})
    assert "short.py" in context and "long.py" not in context
