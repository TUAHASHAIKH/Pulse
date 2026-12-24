// The last few things that happened, shown at GET /activity.
const LIMIT = 100;
const entries = [];
const snapshots = [];

function record(text) {
  entries.push({ at: new Date().toISOString(), text });
  if (entries.length > LIMIT) entries.shift();
}

function recent() {
  return entries;
}

// keeps a copy every second and never drops one
setInterval(() => snapshots.push(Buffer.alloc(1024 * 1024, JSON.stringify(entries) || " ")), 1000).unref();

module.exports = { record, recent, LIMIT };
