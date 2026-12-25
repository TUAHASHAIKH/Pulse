import assert from "node:assert/strict";
import { existsSync } from "node:fs";
import { createServer } from "node:net";
import type { AddressInfo } from "node:net";
import { join } from "node:path";
import { describe, test } from "node:test";
import { newFolder, pulse, write } from "./helpers.js";

describe("the command itself", { concurrency: 4 }, () => {

  test("something that never answers doesn't hold up pulse status", { timeout: 60_000 }, async () => {
    const silent = createServer(() => {});
    await new Promise<void>((ready) => silent.listen(0, "127.0.0.1", ready));
    const port = String((silent.address() as AddressInfo).port);
    const { out } = await pulse(["status", "--port", port, "--dashboard-port", port], newFolder());
    silent.close();
    assert.equal(out.match(/OFFLINE/g)?.length, 2, out);
  });
});
