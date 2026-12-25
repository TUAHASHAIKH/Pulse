/** What the live events say about a review. Without React, so that it can be tested. */

import type { AgentResult, AgentRuntimeState, PulseEvent, RepairResult } from "./socket";

/** An event as the orchestrator remembers it for a page that connects later. Its time is in seconds. */
export type EarlierEvent = Omit<PulseEvent, "id">;

/** True until it was completed, failed or cancelled. A full audit starts and completes once per batch. */
export function isRunning(events: PulseEvent[], reviewId: string): boolean {
  const count = (type: PulseEvent["type"]) => events.filter((e) => e.type === type && e.payload.review_id === reviewId).length;
  return count("review_started") > count("review_completed") && !count("review_cancelled") && !count("review_failed");
}

/**
 * The page connected, maybe not for the first time. `earlier` is everything so
 * far of the reviews that run now: `git push` opens the page when the review has
 * started already. Reviews that this page still thinks are running, but the
 * orchestrator doesn't, ended while nobody told us.
 */
export function catchUp(events: PulseEvent[], earlier: EarlierEvent[], now: number): PulseEvent[] {
  const running = new Map<string, number>(); // id → start of the review, or of its current batch
  for (const e of earlier) if (e.type === "review_started") running.set(e.payload.review_id, e.timestamp * 1000);

  const known = events.filter((e) => e.timestamp < (running.get(e.payload.review_id) ?? Infinity));
  const ended = [...new Set(events.filter((e) => e.type === "review_started").map((e) => e.payload.review_id as string))]
    .filter((id) => !running.has(id) && isRunning(events, id))
    .map((id): PulseEvent => ({
      id: `lost-${id}`,
      timestamp: now,
      type: "review_failed",
      payload: { review_id: id, error: "The connection to Pulse was lost during this review. If it was finished, it is under Recent reviews." },
    }));
  if (!earlier.length && !ended.length) return events;

  const replayed = earlier.map((e, i): PulseEvent => ({ ...e, id: `${e.payload.review_id}-${i}`, timestamp: e.timestamp * 1000 }));
  return [...known, ...replayed, ...ended].sort((a, b) => b.timestamp - a.timestamp); // newest first
}

/** What happened in this review since it, or its current batch, started. Newest first, like `events`. */
export function eventsOf(events: PulseEvent[], reviewId: string): PulseEvent[] {
  const own = events.filter((e) => (e.payload.review_id ?? reviewId) === reviewId);
  const start = own.findIndex((e) => e.type === "review_started");
  return own.slice(0, start + 1);
}

const ofType = (events: PulseEvent[], type: PulseEvent["type"], reviewId: string) => events.filter((e) => e.type === type && e.payload.review_id === reviewId);
const completedResults = (events: PulseEvent[], reviewId: string): AgentResult[] =>
  ofType(events, "review_completed", reviewId).reverse().flatMap((e) => e.payload.results ?? []); // oldest batch first

/**
 * The findings of a review, in the order that repairs count them. Those of the
 * running batch are there as soon as they are checked, before the repairs.
 */
export function resultsOf(events: PulseEvent[], reviewId: string): AgentResult[] {
  const batch = eventsOf(events, reviewId);
  const early = ofType(batch, "review_completed", reviewId).length ? [] : ofType(batch, "findings_ready", reviewId);
  return [...completedResults(events, reviewId), ...early.flatMap((e) => e.payload.results ?? [])];
}

/** Findings with a repair running right now (automatic or on request). */
export function repairsRunningIn(events: PulseEvent[], reviewId: string): Set<number> {
  const running = new Set<number>();
  for (const { type, payload } of [...events].reverse()) { // oldest first
    if (payload.review_id !== reviewId) continue;
    if (type === "review_cancelled" || type === "review_failed") running.clear();
    if (typeof payload.finding_index !== "number") continue;
    const all: number[] = payload.finding_indices?.length ? payload.finding_indices : [payload.finding_index];
    if (type === "repair_started") all.forEach((n) => running.add(n));
    if (type === "repair_succeeded" || type === "repair_failed" || type === "repair_skipped" || type === "repair_completed") all.forEach((n) => running.delete(n));
  }
  if (!isRunning(events, reviewId)) return running;
  // while a full audit runs, its repairs are numbered within their batch
  const before = completedResults(events, reviewId).reduce((n, r) => n + r.findings.length, 0);
  return new Set([...running].map((n) => n + before));
}

/** What each agent is doing, from the events of one review. */
export function agentStatesOf(events: PulseEvent[]): Map<string, AgentRuntimeState> {
  const states = new Map<string, AgentRuntimeState>();

  for (const event of [...events].reverse()) { // oldest first
    if (event.type === "agent_started" || event.type === "repair_started") {
      const agentId =
        event.payload?.agent ||
        (event.type === "repair_started" ? "repair" : "");
      if (agentId) {
        states.set(agentId, {
          agentId,
          status: "running",
          startedAt: event.timestamp,
        });
      }
    }

    if (
      event.type === "agent_completed" ||
      event.type === "repair_succeeded" ||
      event.type === "repair_failed"
    ) {
      const agentId = event.payload?.agent || "repair";
      const existing = states.get(agentId);
      states.set(agentId, {
        agentId,
        status:
          event.type === "repair_failed" || event.payload?.status === "error"
            ? "error"
            : "completed",
        startedAt: existing?.startedAt,
        completedAt: event.timestamp,
        duration: event.payload?.duration ?? existing?.duration,
        findingsCount: event.payload?.findings_count ?? 0,
        error: event.payload?.error,
        summary: event.payload?.summary || event.payload?.explanation,
      });
    }

    if (event.type === "review_cancelled" || event.type === "review_failed") {
      for (const [id, st] of states) {
        if (st.status === "running") states.set(id, { ...st, status: "idle", summary: "cancelled" });
      }
    }
  }
  return states;
}

/** Tokens that the reviews and repairs in these events have used, and the model that answered last. */
export function tokensOf(events: PulseEvent[]): { input: number; output: number; model: string } {
  const total = { input: 0, output: 0, model: "" };
  for (const { type, payload } of events) {
    const work: (AgentResult | RepairResult | undefined)[] =
      type === "review_completed" ? [...(payload.results ?? []), ...(payload.repair_results ?? [])] : type === "repair_completed" ? [payload.repair] : [];
    for (const { token_usage } of work.filter((w) => w !== undefined)) {
      total.input += token_usage?.input_tokens ?? 0;
      total.output += token_usage?.output_tokens ?? 0;
      total.model ||= token_usage?.model ?? "";
    }
  }
  return total;
}

/** Agents that did not finish, with the reason. A full audit answers once per batch: the same reason counts once. */
export function unfinished(results: AgentResult[]): { agent: string; error: string }[] {
  const seen = new Map(results.filter((r) => r.error).map((r) => [`${r.agent_name}: ${r.error}`, { agent: r.agent_name, error: r.error! }]));
  return [...seen.values()];
}

/** The headline of a finished review. "Clean" only when every agent has looked. */
export function verdictOf(results: AgentResult[]): { tone: "crit" | "warn" | "ok"; title: string; text: string } {
  const findings = results.flatMap((r) => r.findings ?? []);
  const critical = findings.filter((f) => f.severity === "critical").length;
  const missing = new Set(unfinished(results).map((u) => u.agent)).size;
  if (critical) {
    return {
      tone: "crit",
      title: critical > 1 ? `${critical} critical findings need attention` : "1 critical finding needs attention",
      text: "Fix them, use a verified repair, or mark false positives so they stop coming back.",
    };
  }
  if (missing) {
    return { tone: "warn", title: "Incomplete — not everything was checked", text: `${missing} agent${missing > 1 ? "s" : ""} did not finish, so problems can have been missed. Run the review again.` };
  }
  if (!results.length) return { tone: "warn", title: "Nothing to review here", text: "The change holds only documentation, lock files or ignored files." };
  return findings.length
    ? { tone: "ok", title: "No critical findings", text: "Warnings and info are worth a look." }
    : { tone: "ok", title: "Clean — nothing found", text: "Every agent finished and has nothing to report." };
}
