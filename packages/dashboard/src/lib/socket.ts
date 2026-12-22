"use client";

import { useEffect, useState, useMemo, useCallback } from "react";
import { io, Socket } from "socket.io-client";
import type { AgentStatus } from "./agents";
import { getOrchestratorUrl } from "./config";

/* ─── Types ─── */

export type Severity = "critical" | "warning" | "info";

export interface Finding {
  file: string;
  line: number;
  severity: Severity;
  category: string;
  title: string;
  explanation: string;
  suggested_fix?: string;
  confidence?: number;
  evidence?: string;
  /** "llm" or "static" (ruff, bandit, secrets scanner, syntax check) */
  source?: string;
  /** e.g. "bandit:B608" when a static tool raised or confirmed it */
  rule_id?: string | null;
  /** other agents that reported the same issue (their copies were removed) */
  also_reported_by?: string[];
  /** shared by different findings on the same lines; fixed with one patch */
  related_group?: string | null;
}

/** A finding together with the agent that reported it. */
export interface AgentFinding extends Finding {
  agent: string;
  /** Position across all agents' findings, as the backend numbers repairs. */
  index: number;
}

export interface StaticAnalysisSummary {
  findings_count: number;
  auto_reported: number;
  tools_run: string[];
  tools_unavailable: string[];
  files_scanned: number;
  duration: number;
}

/** One finished or cancelled review (this session, or saved in .pulse/history). */
export interface ReviewSummary {
  reviewId: string;
  source: string;
  completedAt: number;
  critical: number;
  warning: number;
  info: number;
  agentErrors: number;
  durationSeconds: number;
  status: "completed" | "cancelled";
  /** True when it came from .pulse/history and can be opened */
  saved: boolean;
}

/** A review as saved by the orchestrator (GET /api/reviews/{id}). */
export interface SavedReview {
  review_id: string;
  status: "completed" | "cancelled";
  source: string;
  started_at: number;
  completed_at: number;
  results: AgentResult[];
  repair_results: RepairResult[];
}

interface SavedSummaryApi {
  review_id: string;
  status: "completed" | "cancelled";
  source: string;
  completed_at: number;
  duration_seconds: number;
  critical: number;
  warning: number;
  info: number;
  agent_errors: number;
}

export interface AgentResult {
  agent_name: string;
  findings: Finding[];
  summary: string;
  token_usage: {
    input_tokens: number;
    output_tokens: number;
    model: string;
  };
  duration_seconds: number;
  error?: string;
  /** findings the agent reported that Pulse removed, by reason (low confidence, caps, ...) */
  filtered?: Record<string, number>;
}

export interface RepairResult {
  finding_index: number;
  /** Every finding this patch fixes, when several share the same code (empty: just finding_index) */
  finding_indices?: number[];
  finding_title: string;
  finding_file: string;
  patch: string;
  explanation: string;
  test_output: string;
  tests_passed: boolean;
  attempts_taken: number;
  /** skipped: the flagged code was no longer in the file on disk, so no fix was attempted */
  status: "pending" | "running" | "succeeded" | "failed" | "unverified" | "skipped";
  confidence: number;
  duration_seconds: number;
  error?: string;
}

export interface PulseEvent {
  id: string;
  timestamp: number;
  type:
    | "webhook_received"
    | "review_started"
    | "agent_started"
    | "agent_completed"
    | "review_completed"
    | "review_cancelled"
    | "review_failed"
    | "repair_completed"
    | "repair_started"
    | "repair_attempt"
    | "repair_succeeded"
    | "repair_failed"
    | "repair_skipped"
    | "static_analysis_completed"
    | "findings_suppressed"
    | "fix_delivered";
  payload: Record<string, any>;
}

/** Derived state for an agent's current status in the graph. */
export interface AgentRuntimeState {
  agentId: string;
  status: AgentStatus;
  startedAt?: number;
  completedAt?: number;
  duration?: number;
  findingsCount?: number;
  error?: string;
  summary?: string;
}

/** Derived state for the current review session. */
export interface ReviewSession {
  reviewId: string;
  source: string;
  startedAt: number;
  completedAt?: number;
  totalFindings?: number;
  results?: AgentResult[];
  isActive: boolean;
  cancelled: boolean;
  /** Why the review could not run (e.g. the pull request was not found) */
  error?: string;
  /** Opened from .pulse/history rather than watched live */
  saved: boolean;
}

/** True if this repair's patch fixes that finding (alone or as part of a group). */
export function repairCovers(r: RepairResult, findingIndex: number): boolean {
  return r.finding_index === findingIndex || (r.finding_indices ?? []).includes(findingIndex);
}

/* ─── Constants ─── */


/* ─── Hook ─── */

export function usePulseSocket() {
  const [socket, setSocket] = useState<Socket | null>(null);
  const [isConnected, setIsConnected] = useState(false);
  const [events, setEvents] = useState<PulseEvent[]>([]);

  useEffect(() => {
    const socketInstance = io(getOrchestratorUrl(), {
      path: "/socket.io",
      transports: ["websocket", "polling"],
    });

    socketInstance.on("connect", () => {
      setIsConnected(true);
      console.log("[Pulse] Connected to Orchestrator");
    });

    socketInstance.on("disconnect", () => {
      setIsConnected(false);
      console.log("[Pulse] Disconnected from Orchestrator");
    });

    const addEvent = (type: PulseEvent["type"], payload: Record<string, any>) => {
      setEvents((prev) => [
        {
          id: `${type}-${Date.now()}-${Math.random().toString(36).slice(2, 7)}`,
          timestamp: Date.now(),
          type,
          payload,
        },
        ...prev,
      ]);
    };

    socketInstance.on("webhook_received", (data) => addEvent("webhook_received", data));
    socketInstance.on("review_started", (data) => addEvent("review_started", data));
    socketInstance.on("agent_started", (data) => addEvent("agent_started", data));
    socketInstance.on("agent_completed", (data) => addEvent("agent_completed", data));
    socketInstance.on("review_completed", (data) => addEvent("review_completed", data));
    socketInstance.on("repair_started", (data) => addEvent("repair_started", data));
    socketInstance.on("repair_attempt", (data) => addEvent("repair_attempt", data));
    socketInstance.on("repair_succeeded", (data) => addEvent("repair_succeeded", data));
    socketInstance.on("repair_failed", (data) => addEvent("repair_failed", data));
    socketInstance.on("repair_skipped", (data) => addEvent("repair_skipped", data));
    socketInstance.on("static_analysis_completed", (data) => addEvent("static_analysis_completed", data));
    socketInstance.on("findings_suppressed", (data) => addEvent("findings_suppressed", data));
    socketInstance.on("fix_delivered", (data) => addEvent("fix_delivered", data));
    socketInstance.on("review_cancelled", (data) => addEvent("review_cancelled", data));
    socketInstance.on("review_failed", (data) => addEvent("review_failed", data));
    socketInstance.on("repair_completed", (data) => addEvent("repair_completed", data));

    setSocket(socketInstance);

    return () => {
      socketInstance.disconnect();
    };
  }, []);

  const clearEvents = useCallback(() => setEvents([]), []);

  /* ─── Derived: Agent States ─── */
  const agentStates = useMemo((): Map<string, AgentRuntimeState> => {
    const states = new Map<string, AgentRuntimeState>();

    // Walk events in chronological order (oldest first)
    const chronological = [...events].reverse();

    for (const event of chronological) {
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
  }, [events]);

  /* ─── Saved reviews (.pulse/history) ─── */
  const [savedReviews, setSavedReviews] = useState<ReviewSummary[]>([]);
  const [opened, setOpened] = useState<{ record: SavedReview; at: number } | null>(null);

  // Refetch when connecting and whenever a review or repair finishes
  const finishedCount = events.filter(
    (e) => e.type === "review_completed" || e.type === "review_cancelled" || e.type === "repair_completed"
  ).length;
  useEffect(() => {
    if (!isConnected) return;
    let stale = false;
    fetch(`${getOrchestratorUrl()}/api/reviews?limit=50`)
      .then((r) => r.json())
      .then((data) => {
        if (stale) return;
        const list: SavedSummaryApi[] = data.reviews || [];
        setSavedReviews(
          list.map((r) => ({
            reviewId: r.review_id,
            source: r.source,
            completedAt: r.completed_at * 1000,
            critical: r.critical,
            warning: r.warning,
            info: r.info,
            agentErrors: r.agent_errors,
            durationSeconds: r.duration_seconds,
            status: r.status,
            saved: true,
          }))
        );
      })
      .catch(() => {
        /* older orchestrator without history: keep session-only list */
      });
    return () => {
      stale = true;
    };
  }, [isConnected, finishedCount]);

  /** Load a saved review so the Findings and Repairs views show it. */
  const openReview = useCallback(async (reviewId: string): Promise<boolean> => {
    try {
      const res = await fetch(`${getOrchestratorUrl()}/api/reviews/${encodeURIComponent(reviewId)}`);
      if (!res.ok) return false;
      const record = (await res.json()) as SavedReview;
      setOpened({ record, at: Date.now() });
      return true;
    } catch {
      return false;
    }
  }, []);

  /* ─── Derived: Current Review Session ─── */
  const liveReview = useMemo((): ReviewSession | null => {
    const reviewStarted = events.find((e) => e.type === "review_started");
    if (!reviewStarted) return null;

    const reviewId = reviewStarted.payload.review_id;
    const allStarts = events.filter((e) => e.type === "review_started" && e.payload.review_id === reviewId);
    const allCompletions = events.filter((e) => e.type === "review_completed" && e.payload.review_id === reviewId); // newest first
    const cancelEvent = events.find((e) => e.type === "review_cancelled" && e.payload.review_id === reviewId);
    const cancelled = Boolean(cancelEvent);
    const failEvent = events.find((e) => e.type === "review_failed" && e.payload.review_id === reviewId);

    // It's active if we have more starts than completions (a batch is currently running)
    const isActive = !cancelled && !failEvent && allStarts.length > allCompletions.length;

    const totalFindings = allCompletions.reduce(
      (sum, e) => sum + (e.payload.total_findings || 0),
      0
    );

    return {
      reviewId,
      source: reviewStarted.payload.source,
      startedAt: allStarts[allStarts.length - 1].timestamp, // oldest start event
      completedAt: cancelEvent?.timestamp ?? failEvent?.timestamp ?? (allCompletions.length > 0 ? allCompletions[0].timestamp : undefined), // newest completion
      totalFindings,
      // oldest batch first: repairs point at findings by their number in this order
      results: [...allCompletions].reverse().flatMap((e) => e.payload.results || []),
      isActive,
      cancelled,
      error: failEvent ? failEvent.payload.error || "The review could not run" : undefined,
      saved: false,
    };
  }, [events]);

  // A saved review stays open until a newer review starts
  const showingSaved = opened !== null && opened.at > (liveReview?.startedAt ?? 0);

  const currentReview = useMemo((): ReviewSession | null => {
    if (!showingSaved || !opened) return liveReview;
    const r = opened.record;
    return {
      reviewId: r.review_id,
      source: r.source,
      startedAt: r.started_at * 1000,
      completedAt: r.completed_at * 1000,
      totalFindings: r.results.reduce((n, a) => n + (a.findings?.length || 0), 0),
      results: r.results,
      isActive: false,
      cancelled: r.status === "cancelled",
      saved: true,
    };
  }, [showingSaved, opened, liveReview]);

  /* ─── Derived: Current Review ID ─── */
  const currentReviewId = currentReview?.reviewId || "";

  /* ─── Derived: Latest Findings ─── */
  const latestFindings = useMemo(
    (): Finding[] => (currentReview?.results || []).flatMap((r) => r.findings || []),
    [currentReview]
  );

  /* ─── Derived: Aggregate Metrics ─── */
  const metrics = useMemo(() => {
    const reviewStarts = events.filter((e) => e.type === "review_started");
    const uniqueReviewIds = new Set(reviewStarts.map((e) => e.payload.review_id));
    const totalReviews = uniqueReviewIds.size;

    const reviewCompletions = events.filter((e) => e.type === "review_completed");
    const totalFindings = reviewCompletions.reduce(
      (acc, e) => acc + (e.payload.total_findings || 0),
      0
    );

    let inputTokens = 0;
    let outputTokens = 0;
    const agentTokens: Record<string, { input: number; output: number; model: string; duration: number; findings: number }> = {};

    for (const e of reviewCompletions) {
      const results: AgentResult[] = e.payload.results || [];
      for (const r of results) {
        const inT = r.token_usage?.input_tokens || 0;
        const outT = r.token_usage?.output_tokens || 0;
        inputTokens += inT;
        outputTokens += outT;

        const name = r.agent_name || "unknown";
        if (!agentTokens[name]) {
          agentTokens[name] = { input: 0, output: 0, model: r.token_usage?.model || "", duration: 0, findings: 0 };
        }
        agentTokens[name].input += inT;
        agentTokens[name].output += outT;
        agentTokens[name].duration += r.duration_seconds || 0;
        agentTokens[name].findings += r.findings?.length || 0;
        if (r.token_usage?.model) agentTokens[name].model = r.token_usage.model;
      }
    }

    const totalTokens = inputTokens + outputTokens;

    const criticalCount = reviewCompletions.reduce((acc, e) => {
      const results: AgentResult[] = e.payload.results || [];
      return (
        acc +
        results.reduce(
          (a, r) => a + (r.findings?.filter((f) => f.severity === "critical").length || 0),
          0
        )
      );
    }, 0);

    const warningCount = reviewCompletions.reduce((acc, e) => {
      const results: AgentResult[] = e.payload.results || [];
      return (
        acc +
        results.reduce(
          (a, r) => a + (r.findings?.filter((f) => f.severity === "warning").length || 0),
          0
        )
      );
    }, 0);

    // Real repair counts from events
    const repairsSucceeded = events.filter((e) => e.type === "repair_succeeded").length;
    const repairsFailed = events.filter((e) => e.type === "repair_failed").length;

    // Total review duration from actual events
    let totalDuration = 0;
    for (const e of reviewCompletions) {
      const results: AgentResult[] = e.payload.results || [];
      for (const r of results) {
        totalDuration += r.duration_seconds || 0;
      }
    }

    return {
      totalReviews,
      totalFindings,
      totalTokens,
      inputTokens,
      outputTokens,
      criticalCount,
      warningCount,
      repairsSucceeded,
      repairsFailed,
      agentTokens,
      totalDuration,
    };
  }, [events]);

  /* ─── Derived: Latest Repair Results ─── */
  const latestRepairs = useMemo((): RepairResult[] => {
    if (!currentReviewId) return [];

    const base: RepairResult[] =
      showingSaved && opened
        ? opened.record.repair_results
        : events
            .filter((e) => e.type === "review_completed" && e.payload.review_id === currentReviewId)
            .flatMap((e) => (e.payload.repair_results || []) as RepairResult[]);

    // Repairs requested later (POST /api/repair). Same rule as the orchestrator:
    // a working patch replaces every repair it covers; a failed one only the
    // requested finding's own repair, so a verified fix is never lost.
    let list = [...base];
    for (const e of [...events].reverse()) {
      if (e.type !== "repair_completed" || e.payload.review_id !== currentReviewId || !e.payload.repair) continue;
      const repair = e.payload.repair as RepairResult;
      const replaced =
        repair.status === "failed" || repair.status === "skipped" ? [e.payload.finding_index as number] : repair.finding_indices?.length ? repair.finding_indices : [repair.finding_index];
      list = list.filter((r) => !replaced.some((i) => repairCovers(r, i)));
      list.push(repair);
    }
    return list.sort((a, b) => a.finding_index - b.finding_index);
  }, [events, currentReviewId, showingSaved, opened]);

  /** Findings with a repair running right now (auto or on request). */
  const repairsRunning = useMemo((): Set<number> => {
    const running = new Set<number>();
    for (const e of [...events].reverse()) {
      const i = e.payload?.finding_index;
      if (typeof i !== "number") continue;
      const all: number[] = e.payload?.finding_indices?.length ? e.payload.finding_indices : [i];
      if (e.type === "repair_started") all.forEach((n) => running.add(n));
      if (e.type === "repair_succeeded" || e.type === "repair_failed" || e.type === "repair_skipped" || e.type === "repair_completed") all.forEach((n) => running.delete(n));
      if (e.type === "review_cancelled" || e.type === "review_failed") running.clear();
    }
    return running;
  }, [events]);

  /* ─── Derived: events of the current (latest) review only ─── */
  const currentEvents = useMemo((): PulseEvent[] => {
    if (showingSaved) return [];
    const idx = events.findIndex((e) => e.type === "review_started");
    return idx === -1 ? [] : events.slice(0, idx + 1);
  }, [events, showingSaved]);

  const staticAnalysis = useMemo((): StaticAnalysisSummary | null => {
    const e = currentEvents.find((ev) => ev.type === "static_analysis_completed");
    return e ? (e.payload as StaticAnalysisSummary) : null;
  }, [currentEvents]);

  const suppressedCount = useMemo(
    () =>
      currentEvents
        .filter((e) => e.type === "findings_suppressed")
        .reduce((n, e) => n + (e.payload?.count || 0), 0),
    [currentEvents]
  );

  /* ─── Derived: findings tagged with their agent ─── */
  const agentFindings = useMemo((): AgentFinding[] => {
    const out: AgentFinding[] = [];
    let index = 0;
    for (const r of currentReview?.results || []) {
      for (const f of r.findings || []) {
        out.push({ ...f, agent: r.agent_name, index });
        index += 1;
      }
    }
    return out;
  }, [currentReview]);

  /* ─── Derived: saved reviews plus any from this session not saved yet (newest first) ─── */
  const reviewHistory = useMemo((): ReviewSummary[] => {
    const session = events
      .filter((e) => e.type === "review_completed")
      .map((e): ReviewSummary => {
        const results: AgentResult[] = e.payload.results || [];
        const all = results.flatMap((r) => r.findings || []);
        return {
          reviewId: e.payload.review_id,
          source: e.payload.source,
          completedAt: e.timestamp,
          critical: all.filter((f) => f.severity === "critical").length,
          warning: all.filter((f) => f.severity === "warning").length,
          info: all.filter((f) => f.severity === "info").length,
          agentErrors: results.filter((r) => r.error).length,
          durationSeconds: Math.max(0, ...results.map((r) => r.duration_seconds || 0)),
          status: "completed",
          saved: false,
        };
      });
    const savedIds = new Set(savedReviews.map((r) => r.reviewId));
    const seen = new Set<string>();
    const unsaved = session.filter((r) => !savedIds.has(r.reviewId) && !seen.has(r.reviewId) && seen.add(r.reviewId));
    return [...savedReviews, ...unsaved].sort((a, b) => b.completedAt - a.completedAt);
  }, [events, savedReviews]);

  return {
    socket,
    isConnected,
    currentEvents,
    staticAnalysis,
    suppressedCount,
    agentFindings,
    reviewHistory,
    openReview,
    repairsRunning,
    events,
    clearEvents,
    agentStates,
    currentReview,
    currentReviewId,
    latestFindings,
    latestRepairs,
    metrics,
  };
}
