"use client";

import { useEffect, useMemo, useState } from "react";
import { Activity, Play, ScanSearch, Square } from "lucide-react";
import { NeuralGraph } from "../NeuralGraph/NeuralGraph";
import { EmptyState, PageHeader } from "../ui/PageHeader";
import { getOrchestratorUrl } from "../../lib/config";
import { clock, describeEvent, sourceLabel } from "../../lib/format";
import type { usePulseSocket } from "../../lib/socket";
import ui from "../ui/ui.module.css";
import styles from "./LiveRun.module.css";

type Pulse = ReturnType<typeof usePulseSocket>;
type StepState = "waiting" | "running" | "done" | "error";

const REVIEWERS = ["security", "performance", "code_quality"];

export function LiveRunView({
  pulse,
  onRunReview,
  onFullAudit,
  onOpenFindings,
}: {
  pulse: Pulse;
  onRunReview: () => void;
  onFullAudit: () => void;
  onOpenFindings: () => void;
}) {
  const { currentReview, currentEvents, agentStates, agentFindings, staticAnalysis } = pulse;
  const isActive = currentReview?.isActive ?? false;

  /* Cancel the running review (orchestrator stops agents and sandboxes) */
  const [cancelling, setCancelling] = useState<string | null>(null);
  const cancel = async () => {
    if (!currentReview) return;
    setCancelling(currentReview.reviewId);
    try {
      await fetch(`${getOrchestratorUrl()}/api/review/${encodeURIComponent(currentReview.reviewId)}/cancel`, { method: "POST" });
    } catch {
      setCancelling(null);
    }
  };
  const isCancelling = isActive && cancelling === currentReview?.reviewId;

  /* Ticking clock while a review runs */
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    if (!isActive) return;
    const id = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(id);
  }, [isActive]);
  const elapsed = currentReview
    ? ((currentReview.completedAt && !isActive ? currentReview.completedAt : now) - currentReview.startedAt) / 1000
    : 0;

  /* Pipeline steps, from the events of this review */
  const steps = useMemo(() => {
    const has = (type: string, pred: (p: Record<string, unknown>) => boolean = () => true) =>
      currentEvents.some((e) => e.type === type && pred(e.payload));
    const started = REVIEWERS.filter((a) => agentStates.get(a));
    const reviewersDone = started.length > 0 && started.every((a) => {
      const s = agentStates.get(a)?.status;
      return s === "completed" || s === "error";
    });
    const reviewerError = started.some((a) => agentStates.get(a)?.status === "error");
    const repair = agentStates.get("repair");
    const finished =
      !isActive && (has("review_completed") || Boolean(currentReview?.saved && !currentReview.cancelled));

    const agentsStarted = started.length > 0;
    const staticDone = has("static_analysis_completed") || agentsStarted || finished;

    const list: { label: string; state: StepState; note?: string }[] = [
      { label: "Context", state: currentReview ? (staticDone ? "done" : "running") : "waiting" },
      {
        label: "Static analysis",
        state: staticDone ? "done" : currentReview ? "running" : "waiting",
        note: staticAnalysis ? `${staticAnalysis.findings_count} signal(s)` : undefined,
      },
      {
        label: "Agents",
        state: reviewersDone || finished ? (reviewerError ? "error" : "done") : agentsStarted ? "running" : "waiting",
        note: agentsStarted ? `${started.filter((a) => ["completed", "error"].includes(agentStates.get(a)?.status ?? "")).length}/${started.length} done` : undefined,
      },
      { label: "Validate & dedup", state: repair || finished ? "done" : reviewersDone ? "running" : "waiting" },
      {
        label: "Repair",
        state: repair?.status === "running" ? "running" : repair ? "done" : finished ? "done" : "waiting",
        note: repair && repair.status !== "running" ? repair.summary : undefined,
      },
    ];
    // A cancelled or failed run stops where it was: nothing is still running
    if (currentReview?.cancelled || currentReview?.error) return list.map((st) => (st.state === "running" ? { ...st, state: "waiting" as StepState } : st));
    return list;
  }, [currentEvents, agentStates, currentReview, isActive, staticAnalysis]);

  const doneCount = steps.filter((s) => s.state === "done" || s.state === "error").length;
  const runningIndex = steps.findIndex((s) => s.state === "running");

  const log = useMemo(
    () =>
      currentEvents
        .map((e) => ({ e, d: describeEvent(e) }))
        .filter((x) => x.d !== null)
        .slice(0, 40),
    [currentEvents]
  );

  const header = (
    <PageHeader
      crumb={currentReview ? `review ${currentReview.reviewId.slice(0, 8)} · ${sourceLabel(currentReview.source)}` : "no review yet"}
      title={
        !currentReview
          ? "Live run"
          : isActive
            ? "Reviewing your changes"
            : currentReview.cancelled
              ? "Review cancelled"
              : currentReview.error
                ? "Review failed"
              : "Last review finished"
      }
    >
      {currentReview && <span className={styles.timer} aria-label="Elapsed time">{clock(elapsed)}</span>}
      {isActive && (
        <button type="button" className={ui.btn} onClick={cancel} disabled={isCancelling}>
          <Square size={14} aria-hidden /> {isCancelling ? "Cancelling…" : "Cancel"}
        </button>
      )}
      <button type="button" className={ui.btn} onClick={onFullAudit} disabled={isActive}>
        <ScanSearch size={16} aria-hidden /> Full audit
      </button>
      <button type="button" className={ui.btnPrimary} onClick={onRunReview} disabled={isActive}>
        <Play size={16} aria-hidden /> Run review
      </button>
    </PageHeader>
  );

  return (
    <div className={ui.page}>
      {header}

      <section aria-label="Progress" className={`${ui.card} ${ui.cardPad}`} style={{ display: "flex", flexDirection: "column", gap: 12 }}>
        <div className={ui.muted} style={{ display: "flex", justifyContent: "space-between", fontSize: 13, gap: 12 }}>
          <span>
            {!currentReview
              ? "Waiting for a review — run one here, with `pulse review`, or on git push"
              : currentReview.cancelled
                ? `Cancelled after ${doneCount} of ${steps.length} steps`
                : currentReview.error
                ? currentReview.error
                : runningIndex >= 0
                ? `Step ${runningIndex + 1} of ${steps.length} · ${steps[runningIndex].label.toLowerCase()}`
                : "All steps finished"}
          </span>
          <span>{agentFindings.length > 0 || currentReview ? `${countSoFar(pulse)} finding(s) so far` : ""}</span>
        </div>
        <div className={ui.progress}>
          <div className={ui.progressFill} style={{ width: `${(doneCount / steps.length) * 100}%` }} />
        </div>
        <ol className={styles.steps}>
          {steps.map((s) => (
            <li
              key={s.label}
              className={
                s.state === "done" ? styles.stepDone : s.state === "running" ? styles.stepRunning : s.state === "error" ? styles.stepError : styles.step
              }
            >
              {s.label}
              {s.note && <span className={styles.stepNote}>{s.note}</span>}
            </li>
          ))}
        </ol>
      </section>

      <section aria-label="Agent network" className={styles.graphCard}>
        <h2 className={styles.graphLabel}>AGENT NETWORK</h2>
        <div className={styles.graph}>
          <NeuralGraph agentStates={agentStates} isReviewActive={isActive} />
        </div>
      </section>

      <div className={styles.row}>
        <section aria-label="Findings so far" className={`${ui.card} ${ui.cardPad}`} style={{ flex: "3 1 440px", minWidth: 0 }}>
          <div style={{ display: "flex", alignItems: "baseline", marginBottom: 8 }}>
            <h2 className={ui.cardTitle} style={{ flex: 1 }}>Findings so far</h2>
            {agentFindings.length > 0 && (
              <button type="button" className={`${ui.btnQuiet} ${ui.btnSmall}`} onClick={onOpenFindings}>
                Open findings
              </button>
            )}
          </div>
          {agentFindings.length === 0 ? (
            <p className={ui.muted} style={{ fontSize: 13, padding: "8px 0" }}>
              {isActive ? "Findings appear here as each agent finishes." : "Nothing reported."}
            </p>
          ) : (
            [...agentFindings]
              .sort((a, b) => rank(b.severity) - rank(a.severity))
              .slice(0, 6)
              .map((f) => (
                <div key={f.index} className={styles.findingRow}>
                  <span className={ui[`dot${f.severity}`]} aria-label={f.severity} />
                  <span style={{ flex: 1, minWidth: 0 }}>{f.title}</span>
                  <span className={`${ui.mono} ${ui.ghost}`} style={{ fontSize: 12 }}>
                    {f.file}:{f.line}
                  </span>
                </div>
              ))
          )}
        </section>

        <section aria-label="Activity" className={`${ui.card} ${ui.cardPad}`} style={{ flex: "2 1 320px", minWidth: 0 }}>
          <h2 className={ui.cardTitle} style={{ marginBottom: 12 }}>Activity</h2>
          {log.length === 0 ? (
            <EmptyState icon={<Activity size={20} aria-hidden />} title="No activity yet" />
          ) : (
            <ol className={styles.log} aria-live="polite">
              {log.map(({ e, d }) => (
                <li key={e.id} className={styles.logItem}>
                  <span className={styles.logTime}>{currentReview ? clock((e.timestamp - currentReview.startedAt) / 1000) : ""}</span>
                  <span className={styles[`tone${d!.tone}`]}>{d!.text}</span>
                </li>
              ))}
            </ol>
          )}
        </section>
      </div>
    </div>
  );
}

function rank(sev: string): number {
  return sev === "critical" ? 3 : sev === "warning" ? 2 : 1;
}

/** Findings reported so far: final results, else the running total from agent_completed events. */
function countSoFar(pulse: Pulse): number {
  if (pulse.agentFindings.length > 0) return pulse.agentFindings.length;
  let n = 0;
  pulse.agentStates.forEach((s, id) => {
    if (id !== "repair" && s.status === "completed") n += s.findingsCount ?? 0;
  });
  return n;
}
