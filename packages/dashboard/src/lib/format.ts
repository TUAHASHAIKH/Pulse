import type { PulseEvent } from "./socket";

export const AGENT_LABELS: Record<string, string> = {
  security: "Security",
  performance: "Performance",
  code_quality: "Code quality",
  repair: "Repair",
};

export function agentLabel(id: string): string {
  return AGENT_LABELS[id] ?? id.replace(/_/g, " ");
}

export function sourceLabel(source?: string): string {
  switch (source) {
    case "cli":
      return "pulse review";
    case "github_pr":
      return "GitHub pull request";
    case "manual":
      return "dashboard";
    case "local":
      return "local changes";
    case "full_audit":
      return "full audit";
    default:
      return source || "review";
  }
}

/** mm:ss */
export function clock(seconds: number): string {
  const s = Math.max(0, Math.floor(seconds));
  return `${String(Math.floor(s / 60)).padStart(2, "0")}:${String(s % 60).padStart(2, "0")}`;
}

export function timeAgo(ts: number, now = Date.now()): string {
  const s = Math.round((now - ts) / 1000);
  if (s < 60) return "just now";
  const m = Math.round(s / 60);
  if (m < 60) return `${m} min ago`;
  const h = Math.round(m / 60);
  if (h < 24) return `${h} h ago`;
  return new Date(ts).toLocaleDateString();
}

export type Tone = "normal" | "crit" | "ok" | "dim";

/** One line for the activity log, or null for events not worth showing. */
export function describeEvent(e: PulseEvent): { text: string; tone: Tone } | null {
  const p = e.payload || {};
  switch (e.type) {
    case "webhook_received":
      return { text: `webhook received${p.repo ? ` · ${p.repo}` : ""}`, tone: "dim" };
    case "review_started":
      return { text: `review started · ${sourceLabel(p.source)}`, tone: "normal" };
    case "static_analysis_completed":
      return {
        text: `static analysis · ${p.findings_count ?? 0} signal(s) in ${p.files_scanned ?? 0} file(s)`,
        tone: "normal",
      };
    case "agent_started":
      return { text: `${agentLabel(p.agent)} started`, tone: "dim" };
    case "agent_completed":
      if (p.status === "error") return { text: `${agentLabel(p.agent)} failed · ${p.error ?? "unknown error"}`, tone: "crit" };
      return {
        text:
          p.agent === "repair"
            ? `repair finished · ${p.summary ?? ""}`
            : `${agentLabel(p.agent)} finished · ${p.findings_count ?? 0} finding(s)${p.duration != null ? ` · ${Number(p.duration).toFixed(1)}s` : ""}`,
        tone: "normal",
      };
    case "findings_suppressed":
      return { text: `${p.count} finding(s) suppressed (pulse-ignore / feedback)`, tone: "dim" };
    case "repair_started":
      return { text: `repairing “${p.finding_title}”`, tone: "normal" };
    case "repair_attempt":
      return {
        text: `attempt ${p.attempt}/${p.max_attempts} · ${p.status === "testing_fix" ? "testing in sandbox" : "writing fix"}`,
        tone: "dim",
      };
    case "repair_succeeded":
      return { text: `fix verified · ${p.finding_title ?? ""}`, tone: "ok" };
    case "repair_failed":
      return { text: `repair failed · ${p.finding_title ?? p.error ?? ""}`, tone: "crit" };
    case "repair_skipped":
      return { text: `repair skipped · ${p.finding_title ?? ""} · code already changed on disk`, tone: "dim" };
    case "review_completed":
      return { text: `review complete · ${p.total_findings ?? 0} finding(s)`, tone: "ok" };
    case "review_cancelled":
      return { text: "review cancelled", tone: "dim" };
    case "review_failed":
      return { text: `review failed · ${p.error ?? ""}`, tone: "crit" };
    case "repair_completed":
      return p.error
        ? { text: `repair failed · ${p.error}`, tone: "crit" }
        : { text: `repair ${p.repair?.status === "succeeded" ? "verified" : (p.repair?.status ?? "finished")} · ${p.repair?.finding_title ?? ""}`, tone: p.repair?.status === "failed" ? "crit" : "ok" };
    case "fix_delivered":
      return { text: `fix delivered${p.method ? ` · ${p.method}` : ""}`, tone: "ok" };
    default:
      return null;
  }
}

/** Seconds → "41 s" / "2 min 5 s" */
export function duration(seconds: number): string {
  if (!Number.isFinite(seconds)) return "—";
  if (seconds < 60) return `${seconds.toFixed(seconds < 10 ? 1 : 0)} s`;
  return `${Math.floor(seconds / 60)} min ${Math.round(seconds % 60)} s`;
}
