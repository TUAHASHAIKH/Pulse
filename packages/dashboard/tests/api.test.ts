import assert from "node:assert/strict";
import { test } from "node:test";
import { send } from "../src/lib/api";

const ask = async (answer: () => Response) => {
  globalThis.fetch = async () => answer();
  const { ok, message } = await send("POST", "/api/settings", {});
  return { ok, message };
};
const json = (body: unknown, status = 200) => () => new Response(JSON.stringify(body), { status });

test("the reason of an error is shown, wherever the orchestrator puts it", async () => {
  assert.deepEqual(await ask(json({ success: true, message: "Applied" })), { ok: true, message: "Applied" });
  assert.deepEqual(await ask(json({ success: false, message: "Does not fit" })), { ok: false, message: "Does not fit" });
  assert.deepEqual(await ask(json({ status: "error", message: "Wrong key" })), { ok: false, message: "Wrong key" });
  assert.deepEqual(await ask(json({ detail: "Not a possible value: x" }, 422)), { ok: false, message: "Not a possible value: x" });
  assert.match((await ask(json({ detail: [{ msg: "field required" }] }, 422))).message, /HTTP 422/);
  assert.match((await ask(() => new Response("Internal Server Error", { status: 500 }))).message, /HTTP 500/);
  assert.match((await ask(() => { throw new TypeError("Failed to fetch"); })).message, /pulse start/);
});
