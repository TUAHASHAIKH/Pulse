// The last few things that happened, shown at GET /activity.
const LIMIT = 100;
const entries = [];

function record(text) {
  entries.push({ at: new Date().toISOString(), text });
  if (entries.length > LIMIT) entries.shift();
}

function recent() {
  return entries;
}

module.exports = { record, recent, LIMIT };
