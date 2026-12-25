/** What the live events say about a review. Without React, so that it can be tested. */

import type { PulseEvent } from "./socket";

/** An event as the orchestrator remembers it for a page that connects later. */
export interface EarlierEvent {
  type: PulseEvent["type"];
  payload: Record<string, any>;
  /** seconds since 1970 */
  timestamp: number;
}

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
