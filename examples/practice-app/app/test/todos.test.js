const { test, before, after } = require("node:test");
const assert = require("node:assert");
const { createServer } = require("../server");

let server;
let base;

before(async () => {
  server = createServer();
  await new Promise((resolve) => server.listen(0, "127.0.0.1", resolve));
  base = `http://127.0.0.1:${server.address().port}`;
});
after(() => server.close());

const call = (method, path, body) =>
  fetch(base + path, { method, body: body && JSON.stringify(body) });

test("health check answers", async () => {
  assert.equal((await call("GET", "/health")).status, 200);
});

test("adds and lists a task", async () => {
  const added = await (await call("POST", "/todos", { title: " Buy milk " })).json();
  assert.equal(added.title, "Buy milk");
  const all = await (await call("GET", "/todos")).json();
  assert.ok(all.some((t) => t.id === added.id));
});

test("refuses a task without a title", async () => {
  assert.equal((await call("POST", "/todos", {})).status, 400);
});

test("renames a task", async () => {
  const added = await (await call("POST", "/todos", { title: "Old" })).json();
  const renamed = await (await call("PUT", `/todos/${added.id}`, { title: "New" })).json();
  assert.equal(renamed.title, "New");
});

test("updating a missing task gives 404", async () => {
  assert.equal((await call("PUT", "/todos/9999", { title: "x" })).status, 404);
});
