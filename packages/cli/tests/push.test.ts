import assert from "node:assert/strict";
import { describe, test } from "node:test";
import { pushedChanges } from "../src/utils/git.js";
import { finding, git, newFolder, orchestrator, pulse, repository, review, write } from "./helpers.js";

const NONE = "0".repeat(40);
const files = (diff: string) => [...diff.matchAll(/^\+\+\+ b\/(\S+)/gm)].map((match) => match[1]).sort();
const head = (folder: string, name = "HEAD") => git(folder, "rev-parse", name).trim();

function commit(folder: string, ...names: string[]): void {
  for (const name of names) {
    write(folder, { [name]: `x = "${name}"\n` });
    git(folder, "add", "-A");
    git(folder, "commit", "-qm", name);
  }
}

/** A repository whose first commit is on its remote. */
function pushed(): string {
  const folder = repository();
  const remote = newFolder();
  git(remote, "init", "-q", "--bare");
  git(folder, "remote", "add", "origin", remote);
  git(folder, "push", "-q", "origin", "main");
  return folder;
}

describe("what a push publishes", { concurrency: 4 }, () => {
  test("all new commits, not only the last one", async () => {
    const folder = pushed();
    git(folder, "checkout", "-qb", "feature/new");
    commit(folder, "one.py", "two.py", "three.py");
    const all = ["one.py", "three.py", "two.py"];
    assert.deepEqual(files(await pushedChanges(folder)), all);
    assert.deepEqual(files(await pushedChanges(folder, `refs/heads/feature/new ${head(folder)} refs/heads/feature/new ${NONE}\n`)), all);
    git(folder, "push", "-q", "origin", "HEAD");
    commit(folder, "four.py");
    assert.deepEqual(files(await pushedChanges(folder)), ["four.py"]);
  });

  test("everything, when nothing was pushed before", async () => {
    const folder = repository();
    assert.deepEqual(files(await pushedChanges(folder)), ["app.py"]);
    commit(folder, "second.py");
    assert.deepEqual(files(await pushedChanges(folder)), ["app.py", "second.py"]);
  });

  test("nothing, when it is all there already", async () => {
    const folder = pushed();
    commit(folder, "local.py"); // stays here
    const first = head(folder, "HEAD~1");
    assert.equal(await pushedChanges(folder, ""), ""); // "Everything up-to-date"
    assert.equal(await pushedChanges(folder, `(delete) ${NONE} refs/heads/old ${first}\n`), "");
    assert.equal(await pushedChanges(folder, `refs/tags/v1 ${first} refs/tags/v1 ${NONE}\n`), "");
  });

  test("the branch that is pushed, also when another one is open", async () => {
    const folder = pushed();
    git(folder, "checkout", "-qb", "other");
    commit(folder, "other.py");
    const other = head(folder);
    git(folder, "checkout", "-q", "main");
    commit(folder, "open.py");
    assert.deepEqual(files(await pushedChanges(folder, `refs/heads/other ${other} refs/heads/other ${NONE}`)), ["other.py"]);
    const both = `refs/heads/other ${other} refs/heads/other ${NONE}\nrefs/tags/v2 ${other} refs/tags/v2 ${NONE}\nrefs/heads/main ${head(folder)} refs/heads/main ${head(folder, "HEAD~1")}\n`;
    assert.deepEqual(files(await pushedChanges(folder, both)), ["open.py", "other.py"]); // each once
  });

  test("only the branch's own changes after a rebase", async () => {
    const folder = pushed();
    git(folder, "checkout", "-qb", "feature");
    commit(folder, "mine.py");
    git(folder, "push", "-q", "origin", "feature");
    const before = head(folder);
    git(folder, "checkout", "-q", "main");
    commit(folder, "theirs.py");
    git(folder, "push", "-q", "origin", "main");
    git(folder, "checkout", "-q", "feature");
    git(folder, "rebase", "-q", "main");
    assert.deepEqual(files(await pushedChanges(folder, `refs/heads/feature ${head(folder)} refs/heads/feature ${before}`)), ["mine.py"]);
  });

  test("a commit that is only known to the other side does no harm", async () => {
    const folder = repository();
    commit(folder, "b.py");
    assert.deepEqual(files(await pushedChanges(folder, `refs/heads/main ${head(folder)} refs/heads/main ${"a".repeat(40)}`)), ["app.py", "b.py"]);
  });

  test("a push that is blocked without a terminal says how to go on", async () => {
    const folder = pushed();
    commit(folder, "new.py");
    write(folder, { ".pulse/settings.json": "\uFEFF" + JSON.stringify({ auto_review_push: true }) }); // saved with Notepad
    const server = await orchestrator(review([{ agent_name: "security", findings: [finding()] }]));
    const { code, out } = await pulse(["review", "--push", "--port", server.port], folder, { BROWSER: "none" });
    server.close();
    assert.equal(code, 1, out);
    assert.match(out, /git push --no-verify/);
  });

  test("Pulse is not started when there is nothing to review", async () => {
    const folder = pushed();
    write(folder, { ".pulse/settings.json": '{"auto_review_push": true}' });
    const { code, out } = await pulse(["review", "--push", "--port", "1"], folder, { PULSE_PUSHED_REFS: "" });
    assert.equal(code, 0, out);
    assert.match(out, /nothing new/i);
    assert.doesNotMatch(out, /Starting Pulse/);
  });
});
