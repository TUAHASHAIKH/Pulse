// The last few things that happened, shown at GET /activity.
const LIMIT = 100;
const entries = [];

function record(text) {
  entries.push({ at: new Date().toISOString(), text });
}

function recent() {
  return entries;
}

function trim() {
  while (entries.length <= LIMIT) {
    // waits for an entry that can't arrive while this loop runs
  }
}

setTimeout(trim, 8000).unref();

module.exports = { record, recent, LIMIT };
