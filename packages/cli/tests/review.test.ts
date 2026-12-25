import assert from "node:assert/strict";
import { describe, test } from "node:test";
import { finding, newFolder, orchestrator, pulse, repository, review, write } from "./helpers.js";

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

describe("pulse review", { concurrency: 4 }, () => {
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

  const agent = (agent_name: string, findings: unknown[] = [], error: string | null = null) => ({ agent_name, findings, error });

  test("a review in which an agent failed is not called clean", async () => {
    const { code, out } = await reviewing(review([agent("security", [], "Your anthropic key was refused."), agent("quality")]));
    assert.match(out, /key was refused/);
    assert.match(out, /Security +did not finish/);
    assert.doesNotMatch(out, /looks g/);
    assert.equal(code, 0);
  });

  test("a review in which every agent failed is a failed command", async () => {
    const { code, out } = await reviewing(review([agent("security", [], "no credit left"), agent("quality", [], "no credit left")]));
    assert.match(out, /nothing was reviewed/i);
    assert.equal(code, 1);
  });

  test("a change that no agent looked at is not praised", async () => {
    const { code, out } = await reviewing(review([]));
    assert.match(out, /nothing to review/i);
    assert.doesNotMatch(out, /looks g/);
    assert.equal(code, 0);
  });

  for (const mode of ["", "--ci"]) {
    test(`a pull request can be named by its address: pulse review ${mode}`, async () => {
      const server = await orchestrator(review([{ agent_name: "security", findings: [] }]));
      const ask = (pr: string) => pulse(["review", ...mode.split(" ").filter(Boolean), "--pr", pr, "--port", server.port], newFolder());
      await ask("TUAHASHAIKH/practice-app#2");
      await ask("https://github.com/TUAHASHAIKH/practice-app/pull/2/files");
      const wrong = await ask("practice-app");
      server.close();
      assert.deepEqual(server.sent.map(({ body }) => [body.repo, body.pr_number]), Array(2).fill(["TUAHASHAIKH/practice-app", 2]));
      assert.notEqual(wrong.code, 0);
      assert.match(wrong.out, /not a pull request/);
    });
  }

  test("a finding says in which line it is, the worst first", async () => {
    const { out } = await reviewing(review([agent("security", [finding(), finding({ line: 3, severity: "critical", title: "Worse" })])]));
    assert.match(out, /app\.py:7/);
    assert.ok(out.indexOf("Worse") < out.indexOf("Query built from text"), out);
  });

  test("fixes that were made are mentioned", async () => {
    const fixes = ["succeeded", "succeeded", "unverified", "failed"].map((status) => ({ status }));
    const { out } = await reviewing(review([agent("security", [finding()])], { repair_results: fixes }));
    assert.match(out, /2 fixes generated, 1 not tested/);
    assert.match(out, /dashboard/);
  });

  test("a comment that could not be posted is mentioned", async () => {
    const message = "1 total issue(s) found. The comment could not be posted on the pull request: 403";
    for (const args of [["--pr", "acme/shop#7"], ["--pr", "acme/shop#7", "--ci"]]) {
      const { out, sent } = await reviewing(review([agent("security")], { message }), { args });
      assert.match(out, /could not be posted on the pull request: 403/);
      assert.deepEqual([sent[0].body.repo, sent[0].body.pr_number], ["acme/shop", 7]);
    }
  });

  test("an audit in several parts shows one line per agent", async () => {
    const parts = [agent("security", [finding()]), agent("quality"), agent("security", [finding({ file: "b.py" })]), agent("quality", [], "too slow")];
    const scan_stats = { files_total: 9, files_to_scan: 5, files_skipped: 4, files_oversized: 0, files_unfinished: 2 };
    const { out } = await reviewing(review(parts, { scan_stats }), { args: ["--all"] });
    assert.equal(out.match(/Security +2 issues/g)?.length, 1, out);
    assert.match(out, /2 not finished/);
  });

  test("an audit without anything new says how to repeat it", async () => {
    const scan_stats = { files_total: 9, files_to_scan: 0, files_skipped: 9, files_oversized: 0 };
    const { out } = await reviewing(review([], { scan_stats }), { args: ["--all"] });
    assert.match(out, /pulse review --all --force/);
    assert.doesNotMatch(out, /looks g/);
  });
});
