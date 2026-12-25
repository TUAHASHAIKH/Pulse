import assert from "node:assert/strict";
import { test } from "node:test";
import { patchLines } from "../src/lib/patch";

const show = (patch: string) => patchLines(patch).map(({ kind, text }) => `${kind}|${text}`);

test("a removed SQL comment is a changed line, not a header", () => {
  assert.deepEqual(show("--- a/q.sql\n+++ b/q.sql\n@@ -1,3 +1,3 @@\n--- old\n+-- new\n SELECT 1\n-++ x\n+++ y\n"),
    ["hunk|@@ -1,3 +1,3 @@", "del|--- old", "add|+-- new", "same| SELECT 1", "del|-++ x", "add|+++ y"]);
});

test("every file of a patch is named, git's other header lines are left out", () => {
  const file = (name: string) => `diff --git a/${name} b/${name}\nindex 1..2 100644\n--- a/${name}\n+++ b/${name}\n@@ -1 +1 @@\n-a\n+b\n`;
  assert.deepEqual(show(file("one.py") + file("two.py")), ["hunk|@@ -1 +1 @@", "del|-a", "add|+b", "file|two.py", "hunk|@@ -1 +1 @@", "del|-a", "add|+b"]);
});

test("no line is left out when the AI miscounted them", () => {
  assert.deepEqual(show("--- a/one.py\n+++ b/one.py\n@@ -1 +1 @@\n-a\n+b\n-c\n+d\n--- a/two.py\n+++ b/two.py\n@@ -1 +1 @@\n-e\n+f\n"),
    ["hunk|@@ -1 +1 @@", "del|-a", "add|+b", "del|-c", "add|+d", "file|two.py", "hunk|@@ -1 +1 @@", "del|-e", "add|+f"]);
  assert.deepEqual(show("--- a/one.py\n+++ b/one.py\n@@ -1,9 +1,9 @@\n-a\n+b\ndiff --git a/two.py b/two.py\n--- a/two.py\n+++ b/two.py\n@@ -1 +1 @@\n-e\n"),
    ["hunk|@@ -1,9 +1,9 @@", "del|-a", "add|+b", "file|two.py", "hunk|@@ -1 +1 @@", "del|-e"]);
  assert.deepEqual(show("not a patch at all"), ["same|not a patch at all"]);
});
