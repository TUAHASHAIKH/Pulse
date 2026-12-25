import assert from "node:assert/strict";
import { describe, test } from "node:test";
import { agentStatesOf, catchUp, eventsOf, isRunning, repairsRunningIn, resultsOf, tokensOf, unfinished, verdictOf } from "../src/lib/review";
import type { AgentResult, PulseEvent } from "../src/lib/socket";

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

describe("the findings", () => {
  const found = (...titles: string[]) => ({ results: [{ agent_name: "security", findings: titles.map((title) => ({ title })) }] });
  const titles = (events: PulseEvent[], id: string) => resultsOf(events, id).flatMap((r) => r.findings.map((f) => f.title));

  test("are there before the repairs, and only once after them", () => {
    const repairing = live("a", "review_started", ["findings_ready", found("x", "y")], ["repair_started", { finding_index: 1 }]);
    assert.deepEqual(titles(repairing, "a"), ["x", "y"]);
    assert.deepEqual(titles([...live("a", ["review_completed", found("x", "y")]), ...repairing], "a"), ["x", "y"]);
    assert.deepEqual(titles([...live("a", "review_cancelled"), ...repairing], "a"), ["x", "y"]);
    assert.deepEqual(titles(repairing, "b"), []);
  });

  test("of a full audit keep their numbers: repairs of the second batch count on", () => {
    const first = live("a", "review_started", ["findings_ready", found("x", "y")], ["review_completed", found("x", "y")]);
    const second = live("a", "review_started", ["findings_ready", found("z")], ["repair_started", { finding_index: 0 }]);
    assert.deepEqual(titles([...second, ...first], "a"), ["x", "y", "z"]);
    assert.deepEqual([...repairsRunningIn([...second, ...first], "a")], [2]);
  });

  test("a repair on request has the number of the whole review", () => {
    const audit = [...live("a", "review_started", ["review_completed", found("z")]), ...live("a", "review_started", ["review_completed", found("x", "y")])];
    const asked = live("a", ["repair_started", { finding_index: 2, finding_indices: [1, 2] }]);
    assert.deepEqual([...repairsRunningIn([...asked, ...audit], "a")], [1, 2]);
    assert.equal(repairsRunningIn([...live("a", ["repair_completed", { finding_index: 2, finding_indices: [1, 2] }]), ...asked, ...audit], "a").size, 0);
  });
});

test("the tokens of repairs count too, they are usually the larger part", () => {
  const used = (input_tokens: number, output_tokens: number) => ({ token_usage: { input_tokens, output_tokens } });
  const events = live("a", "review_started", ["review_completed", { results: [used(10, 1), {}], repair_results: [used(200, 20)] }], ["repair_completed", { repair: used(3000, 300) }], ["repair_completed", { error: "x" }]);
  assert.deepEqual(tokensOf(events), { input: 3210, output: 321, model: "" });
});

test("a repair on request also names the model that was used", () => {
  const events = live("a", ["repair_completed", { repair: { token_usage: { input_tokens: 5, output_tokens: 1, model: "claude" } } }]);
  assert.deepEqual(tokensOf(events), { input: 5, output: 1, model: "claude" });
  assert.equal(tokensOf([]).model, "");
});

describe("the headline of a review", () => {
  const agent = (agent_name: string, severities: string[] = [], error?: string) => ({ agent_name, findings: severities.map((severity) => ({ severity })), error }) as AgentResult;
  const title = (...results: AgentResult[]) => verdictOf(results).title;

  test("says clean only when every agent has looked", () => {
    assert.match(title(agent("security"), agent("performance")), /^Clean/);
    assert.match(title(agent("security"), agent("performance", [], "timed out")), /^Incomplete/);
    assert.match(title(agent("security", ["warning"]), agent("performance", [], "timed out")), /^Incomplete/);
    assert.match(title(), /^Nothing to review/);
  });

  test("puts critical findings first", () => {
    assert.match(title(agent("security", ["critical", "info"]), agent("performance", [], "timed out")), /^1 critical finding needs/);
    assert.match(title(agent("security", ["warning"])), /^No critical/);
  });

  test("names a failed agent of a full audit once, not once per batch", () => {
    const results = [agent("security", [], "wrong key"), agent("security", [], "wrong key"), agent("security"), agent("performance", [], "timed out")];
    assert.deepEqual(unfinished(results), [{ agent: "security", error: "wrong key" }, { agent: "performance", error: "timed out" }]);
    assert.match(verdictOf(results).text, /^2 agents/);
  });
});
