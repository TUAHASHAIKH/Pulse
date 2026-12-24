const http = require("node:http");
const { loadConfig } = require("./config");
const todos = require("./todos");
const activity = require("./activity");

function send(res, status, body) {
  res.writeHead(status, { "Content-Type": "application/json" });
  res.end(JSON.stringify(body));
}

async function readJson(req) {
  let text = "";
  for await (const chunk of req) text += chunk;
  return text ? JSON.parse(text) : {};
}

async function handle(req, res) {
  const { pathname } = new URL(req.url, "http://localhost");
  const id = pathname.match(/^\/todos\/(\d+)$/)?.[1];

  if (pathname === "/health") return send(res, 200, { status: "ok" });
  if (pathname === "/activity") return send(res, 200, activity.recent());
  if (pathname === "/todos" && req.method === "GET") return send(res, 200, todos.list());
  if (pathname === "/todos" && req.method === "POST") {
    const todo = todos.add(await readJson(req));
    if (!todo) return send(res, 400, { error: "title is required" });
    activity.record(`added ${todo.id}`);
    return send(res, 201, todo);
  }
  if (id && req.method === "PUT") {
    const todo = todos.update(Number(id), await readJson(req));
    if (!todo) return send(res, 404, { error: "not found" });
    activity.record(`updated ${todo.id}`);
    return send(res, 200, todo);
  }
  return send(res, 404, { error: "not found" });
}

function createServer() {
  return http.createServer((req, res) => {
    handle(req, res).catch((error) => {
      console.error(error);
      send(res, 500, { error: "something went wrong" });
    });
  });
}

if (require.main === module) {
  const { port } = loadConfig();
  createServer().listen(port, () => console.log(`To-do API listening on ${port}`));
}

module.exports = { createServer };
