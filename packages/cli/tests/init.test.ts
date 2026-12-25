import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { join } from "node:path";
import { test } from "node:test";
import { ensureGitignore } from "../src/commands/init.js";
import { git, newFolder, repository, write } from "./helpers.js";

const read = (folder: string, name: string) => readFileSync(join(folder, name), "utf-8");

test("the file with the keys never gets into git, whatever .gitignore holds", async () => {
  for (const before of [null, "", "dist\r\n", ".pulseignore\n", "# .pulse is for Pulse\n", "!.pulse/\n", ".pulse/\n", "/.pulse\n", ".pulse/*\n"]) {
    const folder = repository();
    write(folder, { ".pulse/config.json": "{}", ...(before === null ? {} : { ".gitignore": before }) });
    await ensureGitignore(folder);
    const after = read(folder, ".gitignore");
    git(folder, "add", "-A");
    assert.equal(git(folder, "ls-files", ".pulse"), "", `with .gitignore ${JSON.stringify(before)}`);
    await ensureGitignore(folder);
    assert.equal(read(folder, ".gitignore"), after); // once is enough
    assert.ok(after.startsWith((before ?? "").trimEnd()));
  }
});

test("a folder without git gets the line too", async () => {
  const folder = newFolder();
  write(folder, { ".gitignore": ".pulseignore\n" });
  await ensureGitignore(folder);
  await ensureGitignore(folder);
  assert.equal(read(folder, ".gitignore"), ".pulseignore\n\n# Pulse local data\n.pulse/\n");
});
