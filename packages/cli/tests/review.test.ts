import assert from "node:assert/strict";
import { test } from "node:test";
import { finding, orchestrator, pulse, repository, review, write } from "./helpers.js";

/** Runs `pulse review …` in a repository with one changed line. */
async function reviewing(answer: unknown, { status = 200, args = [] as string[] } = {}) {
  const folder = repository();
  write(folder, { "app.py": "a = 2\n" });
  const server = await orchestrator(answer, status);
  try {
    return { ...(await pulse(["review", "--port", server.port, ...args], folder)), sent: server.sent };
  } finally {
    server.close();
  }
}

for (const args of [[], ["--ci"], ["--all"]]) {
  test(`an error of the server is not a clean review: pulse review ${args.join(" ")}`, async () => {
    const refused = await reviewing({ detail: [{ msg: "Field required", loc: ["body", "diff"] }] }, { status: 422, args });
    assert.match(refused.out, /Field required/);
    assert.doesNotMatch(refused.out, /looks g|no findings/i);
    assert.equal(refused.code, args[0] === "--ci" ? 2 : 1);
  });
}

test("a server that breaks is not a clean review", async () => {
  const broken = await reviewing("Internal Server Error", { status: 500, args: ["--ci"] });
  assert.match(broken.out, /HTTP 500/);
  assert.equal(broken.code, 2);
});

test("a cancelled review does not pass in CI", async () => {
  const { code, out } = await reviewing({ status: "cancelled", results: [] }, { args: ["--ci"] });
  assert.match(out, /cancelled/i);
  assert.equal(code, 2);
});
