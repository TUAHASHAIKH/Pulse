import assert from "node:assert/strict";
import { existsSync, renameSync } from "node:fs";
import { join } from "node:path";
import { test } from "node:test";
import { ensureVenv, findPython, installDeps } from "../src/utils/python.js";
import { git, repository, write } from "./helpers.js";

test("Python is found with its version", async () => {
  assert.match((await findPython()).version, /^3\.1[1-9]\.\d+$/);
});

test("the Python environment repairs itself", async () => {
  // one environment for all of it: making one takes a while
  const project = repository({ "requirements.txt": "# one\n" });
  write(project, { ".pulse/.venv/pyvenv.cfg": "home = /gone\n" }); // interrupted, or its Python is gone
  const venv = await ensureVenv(project);
  write(project, { ".pulse/incidents/crash.json": "{}" });
  assert.equal(git(project, "status", "--porcelain"), ""); // also without `pulse init`, a saved crash log does not get into git
  const said: string[] = [];
  assert.equal(await installDeps(venv, join(project, "requirements.txt"), (text) => said.push(text)), true);
  assert.equal(await installDeps(venv, join(project, "requirements.txt"), (text) => said.push(text)), false);
  assert.equal(said.length, 1); // it takes minutes, so whoever waits is told, but only when there is something to install
  assert.match(said[0]!, /first time.*minutes/);
  assert.ok(existsSync(join(venv, ".deps-hash"))); // deleted together with the environment, so both are made again

  const moved = `${project} moved`;
  renameSync(project, moved);
  write(moved, { "requirements.txt": "# two\n" });
  assert.equal(await installDeps(await ensureVenv(moved), join(moved, "requirements.txt"), () => {}), true);

  write(moved, { "requirements.txt": "no-such-package-of-pulse @ file:///nowhere\n" });
  await assert.rejects(installDeps(await ensureVenv(moved), join(moved, "requirements.txt"), () => {}), /ERROR/);
});
