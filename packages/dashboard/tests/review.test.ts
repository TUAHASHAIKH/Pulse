import assert from "node:assert/strict";
import { describe, test } from "node:test";
import { agentStatesOf, catchUp, eventsOf, isRunning } from "../src/lib/review";
import type { PulseEvent } from "../src/lib/socket";

let clock = 1000;
/** Events of one review as the page got them, newest first. */
const live = (reviewId: string, ...what: (PulseEvent["type"] | [PulseEvent["type"], object])[]): PulseEvent[] =>
  what.map((w): PulseEvent => {
    const [type, more] = typeof w === "string" ? [w, {}] : w;
    return { id: `e${++clock}`, timestamp: clock * 1000, type, payload: { review_id: reviewId, ...more } };
  }).reverse();
/** The same events as the orchestrator remembers them: a moment earlier. */
const remembered = (events: PulseEvent[]) => [...events].reverse().map(({ type, payload, timestamp }) => ({ type, payload, timestamp: timestamp / 1000 - 0.05 }));
const types = (events: PulseEvent[]) => events.map((e) => e.type);

describe("a page that connects", () => {
  test("late sees the review that runs already", () => {
    const events = catchUp([], remembered(live("a", "review_started", "agent_started", "agent_completed")), Date.now());
    assert.deepEqual(types(events), ["agent_completed", "agent_started", "review_started"]);
    assert.ok(isRunning(events, "a"));
  });

  test("again knows nothing twice, and gets what it missed", () => {
    const all = live("a", "review_started", "agent_started", "agent_completed");
    const missedTheLast = all.slice(1);
    assert.deepEqual(types(catchUp(missedTheLast, remembered(all), Date.now())), types(all));
  });

  test("again in the middle of a full audit keeps the earlier batches", () => {
    const first = live("a", "review_started", "review_completed");
    const second = live("a", "review_started", "agent_started");
    const events = catchUp([...second, ...first], remembered(second), Date.now());
    assert.deepEqual(types(events), ["agent_started", "review_started", "review_completed", "review_started"]);
    assert.ok(isRunning(events, "a"));
  });

  test("after a restart of Pulse doesn't show the review as running for ever", () => {
    const events = catchUp(live("a", "review_started", "agent_started"), [], Date.now());
    assert.equal(isRunning(events, "a"), false);
    assert.equal(events[0].type, "review_failed");
    assert.match(events[0].payload.error, /connection to Pulse was lost/);
  });

  test("with nothing to catch up on changes nothing", () => {
    const events = live("a", "review_started", "review_completed");
    assert.equal(catchUp(events, [], Date.now()), events);
  });
});

describe("what the agents are doing", () => {
  const states = (events: PulseEvent[], id: string) => Object.fromEntries([...agentStatesOf(eventsOf(events, id))].map(([name, s]) => [name, s.status]));

  test("starts afresh with every review", () => {
    const first = live("a", "review_started", ["agent_started", { agent: "security" }], ["agent_completed", { agent: "security", status: "error" }], "review_completed");
    const second = live("b", "review_started", ["agent_started", { agent: "performance" }]);
    assert.deepEqual(states([...second, ...first], "b"), { performance: "running" });
    assert.deepEqual(states(first, "a"), { security: "error" });
  });

  test("is not mixed up with another review at the same time", () => {
    const mine = live("a", "review_started", ["agent_started", { agent: "security" }]);
    const pullRequest = live("b", "review_started", ["agent_started", { agent: "security" }], ["agent_completed", { agent: "security" }]);
    assert.deepEqual(states([...pullRequest, ...mine], "a"), { security: "running" });
  });

  test("stops with the review", () => {
    assert.deepEqual(states(live("a", "review_started", ["agent_started", { agent: "security" }], "review_cancelled"), "a"), { security: "idle" });
  });
});
