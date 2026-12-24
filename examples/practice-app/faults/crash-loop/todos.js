const todos = new Map();
let nextId = 1;

function list() {
  return [...todos.values()];
}

function add({ title }) {
  if (typeof title !== "string" || !title.trim()) return null;
  const todo = { id: nextId++, title: title.trim(), done: false };
  todos.set(todo.id, todo);
  return todo;
}

function update(id, changes) {
  const todo = todos.get(id);
  if (!todo) return null;
  if (typeof changes.title === "string") todo.title = changes.title.trim();
  if (typeof changes.done === "boolean") todo.done = changes.done;
  return todo;
}

const defaults = { tasks: undefined };
for (const title of defaults.tasks.titles) add({ title });

module.exports = { list, add, update };
