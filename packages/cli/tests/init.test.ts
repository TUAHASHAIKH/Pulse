import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { join } from "node:path";
import { test } from "node:test";
import { ensureGitignore, newConfig } from "../src/commands/init.js";
import { readJson } from "../src/utils/json.js";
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

test("setting up again keeps what GitHub and you already use", () => {
  const before = {
    llm_provider: "openai", llm_api_key: "old", llm_model: "my-model", github_webhook_secret: "known-to-github", github_token: "token", github_app_id: "7",
  };
  const answers = { provider: "openai", key: " new\n", githubToken: "" };
  assert.deepEqual(newConfig(before, answers), { ...before, llm_api_key: "new" });
  assert.equal(newConfig(before, { ...answers, githubToken: " t2 " }).github_token, "t2");
  assert.equal("llm_model" in newConfig(before, { ...answers, provider: "anthropic" }), false); // belongs to OpenAI
});

test("a first set-up makes a webhook secret and no empty token", () => {
  const config = newConfig(null, { provider: "anthropic", key: "k", githubToken: "" });
  assert.match(String(config.github_webhook_secret), /^[0-9a-f]{64}$/);
  assert.deepEqual(Object.keys(config).sort(), ["github_webhook_secret", "llm_api_key", "llm_provider"]);
});

test("a file saved by Notepad or a broken one doesn't stop Pulse", async () => {
  const folder = newFolder();
  write(folder, { "bom.json": '\uFEFF{"a": 1}', "broken.json": '{"a": 1,}', "list.json": "[]" });
  assert.deepEqual(await readJson(join(folder, "bom.json")), { a: 1 });
  for (const name of ["broken.json", "list.json", "missing.json"]) assert.equal(await readJson(join(folder, name)), null);
});
