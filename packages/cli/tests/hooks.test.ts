import assert from "node:assert/strict";
import { execFileSync, spawnSync } from "node:child_process";
import { chmodSync, existsSync, readFileSync, writeFileSync } from "node:fs";
import { delimiter, dirname, join } from "node:path";
import { test } from "node:test";
import { git, newFolder, pulse, repository, write } from "./helpers.js";

const onWindows = process.platform === "win32";
const GIT = execFileSync(onWindows ? "where" : "which", ["git"], { encoding: "utf-8" }).split(/\r?\n/).find((path) => !onWindows || path.includes("cmd"))!;

/** Pushes to an empty repository without a terminal, like the button of an editor. `answer`: how the stand-in pulse ends. */
function push(folder: string, answer: number | null, ...what: string[]): { ok: boolean; out: string; pushed: string | null } {
  const bin = newFolder();
  const saw = join(bin, "saw").replaceAll("\\", "/");
  if (answer !== null) {
    writeFileSync(join(bin, "pulse"), `#!/bin/sh\necho "$* | $PULSE_PUSHED_REFS" > "${saw}"\nexit ${answer}\n`);
    chmodSync(join(bin, "pulse"), 0o755);
  }
  const remote = newFolder();
  git(remote, "init", "-q", "--bare");
  const env = Object.fromEntries(Object.entries(process.env).filter(([name]) => name.toUpperCase() !== "PATH"));
  const PATH = [bin, dirname(GIT), ...(onWindows ? ["C:\\Windows\\System32"] : ["/usr/bin", "/bin"])].join(delimiter);
  const done = spawnSync(GIT, ["push", "-q", remote, ...(what.length ? what : ["HEAD:refs/heads/main"])], { cwd: folder, env: { ...env, PATH }, encoding: "utf-8" });
  return { ok: done.status === 0, out: done.stderr, pushed: existsSync(saw) ? readFileSync(saw, "utf-8") : null };
}

async function withHook(folder = repository()): Promise<string> {
  const { code, out } = await pulse(["hooks", "install"], folder);
  assert.equal(code, 0, out);
  return folder;
}

test("the review decides about a push, also without a terminal", async () => {
  const folder = await withHook();
  const good = push(folder, 0);
  assert.ok(good.ok, good.out);
  assert.match(good.pushed!, /^review --push \| HEAD [0-9a-f]{40} refs\/heads\/main 0{40}/); // it learns what is pushed
  assert.equal(push(folder, 1).ok, false);
});

test("without Pulse a push goes through and says that nothing was reviewed", async () => {
  const { ok, out } = push(await withHook(), null);
  assert.ok(ok, out);
  assert.match(out, /not reviewed/);
});

test("the hook lands where git looks for it", async () => {
  const folder = repository({ "sub/app.py": "a = 1\n" });
  git(folder, "worktree", "add", "-q", join(folder, "..", "tree-of-" + folder.slice(-6)), "-b", "other");
  const worktree = join(folder, "..", "tree-of-" + folder.slice(-6));
  assert.notEqual(push(await withHook(worktree), 0).pushed, null, "in a worktree");
  await pulse(["hooks", "uninstall"], worktree);
  assert.equal(push(worktree, 0).pushed, null, "removed again");

  await withHook(join(folder, "sub"));
  assert.notEqual(push(folder, 0).pushed, null, "installed from a subfolder");
  await pulse(["hooks", "uninstall"], folder);

  git(folder, "config", "core.hooksPath", ".husky");
  assert.notEqual(push(await withHook(folder), 0).pushed, null, "with core.hooksPath");
});

test("installing turns the review on, and status says so when it is off", async () => {
  const folder = repository();
  write(folder, { ".pulse/settings.json": '{"auto_review_push": false, "repair_concurrency": 1}' });
  await withHook(folder);
  assert.deepEqual(JSON.parse(readFileSync(join(folder, ".pulse/settings.json"), "utf-8")), { auto_review_push: true, repair_concurrency: 1 });
  assert.match((await pulse(["hooks", "status"], folder)).out, /active/);
  write(folder, { ".pulse/settings.json": '{"auto_review_push": false}' });
  assert.match((await pulse(["hooks", "status"], folder)).out, /switched off/);
});

test("pulse init knows whether the hook is there", async () => {
  const code = `import { installHere } from ${JSON.stringify(new URL("../src/commands/hooks.ts", import.meta.url).href)}; console.log("installed:", await installHere());`;
  const install = (folder: string) => {
    const args = ["--import", import.meta.resolve("tsx"), "--input-type=module", "-e", code];
    return spawnSync(process.execPath, args, { cwd: folder, encoding: "utf-8" }).stdout.trim().split("\n").at(-1);
  };
  const other = repository();
  write(other, { ".git/hooks/pre-push": "#!/bin/sh\necho mine\n" });
  assert.deepEqual([newFolder(), other, repository()].map(install), ["installed: false", "installed: false", "installed: true"]);
});

test("an older hook of Pulse is replaced, somebody else's never", async () => {
  const folder = repository();
  write(folder, { ".git/hooks/pre-push": "#!/bin/sh\n# pulse-auto-review\nexit 1\n" });
  assert.match((await pulse(["hooks", "install"], folder)).out, /updated/i);
  assert.ok(push(folder, 0).ok);
  write(folder, { ".git/hooks/pre-push": "#!/bin/sh\necho mine\n" });
  assert.match((await pulse(["hooks", "install"], folder)).out, /not created by Pulse/);
  assert.equal(readFileSync(join(folder, ".git/hooks/pre-push"), "utf-8"), "#!/bin/sh\necho mine\n");
});
