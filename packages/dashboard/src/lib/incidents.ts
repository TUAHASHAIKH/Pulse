"use client";

import { useCallback, useEffect, useState } from "react";
import { getOrchestratorUrl } from "./config";

/* What `pulse guard` and `pulse heal` save. They run on their own, so the page asks for news. */

const REFRESH_MS = 5000;

export type FixStatus = "succeeded" | "unverified" | "failed" | "skipped";

export interface IncidentSummary {
  id: string;
  app: string;
  title: string;
  status: "open" | "healing" | "needs_person" | "recovered";
  /** seconds since 1970 */
  started_at: number;
  detected_at: number;
  watch_only: boolean;
  needs_code_fix: boolean;
  fix: { status: FixStatus; proven: boolean } | null;
}

export interface Release {
  image: string;
  image_id: string;
  commit: string | null;
}

export interface Incident extends IncidentSummary {
  recovered_at: number | null;
  release: Release;
  error: { type: string; message: string; file: string; line: number; stack: string } | null;
  logs: string;
  decision: { action: "roll_back" | "restart" | "wait" | "report"; reason: string; target: Release | null };
  actions: { at: number; action: string; worked: boolean; seconds: number; detail: string }[];
  rolled_back_to: Release | null;
  timeline: { at: number; text: string }[];
  /** its GitHub issue, "" without one */
  issue_url: string;
  /** why there is no code to repair, "" when there is */
  no_fix_reason: string;
  repair: {
    commit: string;
    release: string;
    file: string;
    line: number;
    status: FixStatus;
    crash_reproduced: boolean;
    crash_test: string | null;
    crash_test_code: string;
    explanation: string;
    patch: string;
    test_output: string;
    attempts: number;
    seconds: number;
    branch: string | null;
    folder: string;
  } | null;
}

async function get<T>(path: string, signal: AbortSignal): Promise<T> {
  const res = await fetch(`${getOrchestratorUrl()}${path}`, { signal });
  if (!res.ok) throw new Error(res.status === 404 ? "Not found. Is the orchestrator up to date?" : `HTTP ${res.status}`);
  return res.json();
}

/** Loads `path` now and every few seconds. Keeps the last answer when a later request fails. */
function useRefreshed<T>(path: string | null) {
  const [state, setState] = useState<{ path: string | null; data: T | null; error: string | null }>({ path: null, data: null, error: null });

  const load = useCallback(
    async (signal: AbortSignal) => {
      if (!path) return;
      try {
        const data = await get<T>(path, signal);
        setState({ path, data, error: null });
      } catch (err) {
        if (signal.aborted) return;
        const error = err instanceof Error ? err.message : String(err);
        setState((s) => ({ path, data: s.path === path ? s.data : null, error }));
      }
    },
    [path]
  );

  useEffect(() => {
    const stop = new AbortController();
    const tick = () => {
      if (!document.hidden) void load(stop.signal);
    };
    tick();
    const timer = setInterval(tick, REFRESH_MS);
    return () => {
      clearInterval(timer);
      stop.abort();
    };
  }, [load]);

  return state.path === path ? { data: state.data, error: state.error } : { data: null, error: null };
}

export function useIncidents() {
  const { data, error } = useRefreshed<{ incidents: IncidentSummary[] }>("/api/incidents");
  return { incidents: data?.incidents ?? null, error };
}

export function useIncident(id: string | null) {
  const { data, error } = useRefreshed<Incident>(id ? `/api/incidents/${encodeURIComponent(id)}` : null);
  return { incident: data, error };
}
