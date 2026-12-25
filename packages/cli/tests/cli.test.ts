import assert from "node:assert/strict";
import { existsSync } from "node:fs";
import { createServer } from "node:http";
import { createServer as createSilentServer } from "node:net";
import type { AddressInfo } from "node:net";
import { join } from "node:path";
import { describe, test } from "node:test";
import { requestReview } from "../src/utils/api.js";
import { newFolder, pulse, write } from "./helpers.js";

describe("the command itself", { concurrency: 4 }, () => {
  test("something that never answers doesn't hold up pulse status", { timeout: 60_000 }, async () => {
    const silent = createSilentServer(() => {});
    await new Promise<void>((ready) => silent.listen(0, "127.0.0.1", ready));
    const port = String((silent.address() as AddressInfo).port);
    const { out } = await pulse(["status", "--port", port, "--dashboard-port", port], newFolder());
    silent.close();
    assert.equal(out.match(/OFFLINE/g)?.length, 2, out);
  });

  test("Ctrl+C also stops the review in the orchestrator", async (t) => {
    const asked: string[] = [];
    let id = "";
    const server = createServer(async (req, res) => {
      asked.push(req.url!);
      if (req.url!.endsWith("/cancel")) return void res.end("{}");
      let text = "";
      for await (const part of req) text += part;
      id = JSON.parse(text).review_id;
      process.emit("SIGINT"); // the review runs now
    });
    await new Promise<void>((ready) => server.listen(0, "127.0.0.1", ready));
    const code = await new Promise((exited) => {
      t.mock.method(process, "exit", exited as never);
      requestReview(`http://127.0.0.1:${(server.address() as AddressInfo).port}/api/review`, {}).catch(() => {});
    });
    server.closeAllConnections();
    server.close();
    assert.equal(code, 130);
    assert.deepEqual(asked, ["/api/review", `/api/review/${id}/cancel`]);
  });

  test("leaving a question is not an error with a stack trace", async () => {
    const folder = newFolder();
    const { out } = await pulse(["init"], folder); // there is no terminal to answer in
    assert.match(out, /Cancelled/);
    assert.doesNotMatch(out, /ExitPromptError|at file:/);
    assert.equal(existsSync(join(folder, ".pulse")), false);
  });

  test("a problem is one line, not a stack trace", async () => {
    const folder = newFolder();
    write(folder, { ".pulse/cache/llm": "a file where a folder should be" });
    const { code, out } = await pulse(["cache", "status"], folder);
    assert.equal(code, 1);
    assert.doesNotMatch(out, /\n\s+at /);
  });
});
