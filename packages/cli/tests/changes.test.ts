import assert from "node:assert/strict";
import { join } from "node:path";
import { describe, test } from "node:test";
import { pathToFileURL } from "node:url";
import { git, newFolder, orchestrator, pulse, repository, review, write } from "./helpers.js";

/** What `pulse review …`, started in a folder, sends to the orchestrator. */
async function sentFrom(folder: string, ...args: string[]) {
  const server = await orchestrator(review([]));
  try {
    const { code, out } = await pulse(["review", "--port", server.port, ...args], folder);
    return { code, out, ...(server.sent[0]?.body as { diff?: string; project_root?: string }) };
  } finally {
    server.close();
  }
}
const slashes = (path = "") => path.replaceAll("\\", "/").toLowerCase();

describe("which code is reviewed", { concurrency: 4 }, () => {
  for (const args of [[], ["--ci"]]) {
    test(`git settings do not change it: pulse review ${args.join(" ")}`, async () => {
      const folder = repository({ "app.py": "a = 1\n" });
      write(folder, { "app.py": "a = 2\n" });
      const plain = git(folder, "diff");
      for (const [name, value] of [["color.ui", "always"], ["diff.noprefix", "true"], ["diff.external", "echo"], ["diff.context", "0"]]) git(folder, "config", name, value);
      assert.equal((await sentFrom(folder, ...args)).diff, plain);
    });

    test(`it is the same from a subfolder: pulse review ${args.join(" ")}`, async () => {
      const folder = repository({ "app.py": "a = 1\n", "sub/b.py": "b = 1\n" });
      git(folder, "config", "diff.relative", "true");
      write(folder, { "app.py": "a = 2\n", "sub/b.py": "b = 2\n" });
      const { diff, project_root } = await sentFrom(join(folder, "sub"), ...args);
      assert.match(diff!, /a\/app\.py[^]*a\/sub\/b\.py/);
      assert.equal(slashes(project_root), slashes(folder)); // where the paths of the diff start
    });
  }

  test("a change of 6 MB is reviewed", async () => {
    const folder = repository();
    write(folder, { "data.py": "x = 1  # a long line of text\n".repeat(200_000) });
    git(folder, "add", "-A");
    assert.ok((await sentFrom(folder)).diff!.length > 6_000_000);
  });

  test("new files that git does not know yet are mentioned", async () => {
    const folder = repository();
    write(folder, { "new.py": "a = 1\n", ".pulse/x.json": "{}" });
    const only = await sentFrom(folder);
    assert.equal(only.code, 1);
    assert.match(only.out, /new\.py[^]*git add/);
    write(folder, { "app.py": "a = 2\n" });
    const more = await sentFrom(folder);
    assert.match(more.out, /1 new file[^]*new\.py/);
    assert.doesNotMatch(more.out, /x\.json/);
    git(folder, "add", "app.py");
    assert.match((await sentFrom(folder)).out, /staged/);
  });

  test("outside a repository the reason is given", async () => {
    for (const args of [[], ["--ci"]]) assert.match((await sentFrom(newFolder(), ...args)).out, /not a git repository/i);
  });

  test("CI never passes because the clone is too short", async () => {
    const folder = repository();
    write(folder, { "app.py": "a = 2\n" });
    git(folder, "commit", "-qam", "second");
    const short = newFolder();
    git(short, "clone", "-q", "--depth", "1", pathToFileURL(folder).href, "clone");
    const { code, out } = await sentFrom(join(short, "clone"), "--ci");
    assert.equal(code, 2, out);
    assert.match(out, /fetch-depth: 0/);
  });

  test("CI reviews the last commit, also when it is the first one", async () => {
    const folder = repository({ "app.py": "a = 1\n" });
    assert.match((await sentFrom(folder, "--ci")).diff!, /new file[^]*\+a = 1/);
    write(folder, { "app.py": "a = 2\n" });
    git(folder, "commit", "-qam", "second");
    assert.match((await sentFrom(folder, "--ci")).diff!, /-a = 1\n\+a = 2/);
  });

  test("CI compares with a branch of any name", async () => {
    const folder = repository();
    const base = "release/1.0+ü#2&x";
    git(folder, "branch", base);
    write(folder, { "app.py": "a = 2\n" });
    git(folder, "commit", "-qam", "second");
    assert.match((await sentFrom(folder, "--base", base)).diff!, /\+a = 2/);
    const none = await sentFrom(folder, "--base", "nowhere");
    assert.equal(none.code, 2);
    assert.match(none.out, /nowhere/);
  });
});
