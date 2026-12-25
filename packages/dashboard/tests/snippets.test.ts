import assert from "node:assert/strict";
import { test } from "node:test";
import { ignoreComment, newSide } from "../src/lib/snippets";

test("copying a fix keeps the lines of a list", () => {
  const yaml = "steps:\n- run: npm ci\n- run: npm test";
  assert.equal(newSide(yaml), yaml);
  assert.equal(newSide("++count;\n--left;"), "++count;\n--left;");
  assert.equal(newSide("@@ -1,2 +1,2 @@\n-old()\n+fresh()\n same()"), "fresh()\n same()");
});

test("the ignore comment fits the file", () => {
  const comments = ["a.py", "docker/Dockerfile", "q.sql", "web/index.html", "web/site.css", "src/app.ts"].map((file) => ignoreComment(file, "bug"));
  assert.deepEqual(comments, ["# pulse-ignore[bug]", "# pulse-ignore[bug]", "-- pulse-ignore[bug]", "<!-- pulse-ignore[bug] -->", "/* pulse-ignore[bug] */", "// pulse-ignore[bug]"]);
});
