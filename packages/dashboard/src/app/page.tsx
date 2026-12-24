"use client";

import { useCallback, useState } from "react";
import { Sidebar, type ViewId } from "../components/shell/Sidebar";
import { LiveRunView } from "../components/views/LiveRunView";
import { FindingsView } from "../components/views/FindingsView";
import { RepairsView } from "../components/views/RepairsView";
import { IncidentsView } from "../components/views/IncidentsView";
import { SettingsView } from "../components/views/SettingsView";
import { OverviewView } from "../components/views/OverviewView";
import { X } from "lucide-react";
import { getOrchestratorUrl } from "../lib/config";
import ui from "../components/ui/ui.module.css";
import { usePulseSocket } from "../lib/socket";
import styles from "./page.module.css";

interface Notice {
  tone: "info" | "crit";
  text: string;
  /** offer a forced full audit (every file was unchanged since the last one) */
  rescan?: boolean;
}

export default function Dashboard() {
  const [view, setView] = useState<ViewId>("overview");
  const [repairFocus, setRepairFocus] = useState<number | null>(null);
  const pulse = usePulseSocket();
  const { openReview: loadSavedReview, currentReview } = pulse;

  /** Show a review's findings: the one on screen, or load it from .pulse/history. */
  const openReview = useCallback(
    async (reviewId: string) => {
      if (reviewId === currentReview?.reviewId || (await loadSavedReview(reviewId))) setView("findings");
    },
    [currentReview?.reviewId, loadSavedReview]
  );

  // Why a review request ended without running a review (nothing changed, error, ...)
  const [notice, setNotice] = useState<Notice | null>(null);

  const startReview = useCallback(async (path: string, body: object) => {
    setNotice(null);
    setView("live");
    try {
      const res = await fetch(`${getOrchestratorUrl()}${path}`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
      });
      const data = (await res.json().catch(() => ({}))) as { status?: string; review_id?: string; message?: string; scan_stats?: unknown };
      if (!res.ok || data.status === "error") {
        setNotice({ tone: "crit", text: data.message || `The orchestrator could not start the review (HTTP ${res.status}).` });
      } else if (!data.review_id && data.message) {
        // nothing was reviewed: e.g. a full audit with every file unchanged
        setNotice({ tone: "info", text: data.message.replace(/ Use force=true to re-scan everything\.?/, ""), rescan: Boolean(data.scan_stats) });
      }
    } catch (err) {
      setNotice({ tone: "crit", text: `Could not reach the orchestrator: ${err}` });
    }
  }, []);

  const runReview = useCallback(() => startReview("/api/review", {}), [startReview]);
  const runFullAudit = useCallback(() => startReview("/api/review/full", { force: false }), [startReview]);
  const rescanEverything = useCallback(() => startReview("/api/review/full", { force: true }), [startReview]);

  return (
    <div className={styles.root}>
      <Sidebar
        active={view}
        onSelect={setView}
        isConnected={pulse.isConnected}
        isReviewActive={pulse.currentReview?.isActive ?? false}
        findingsCount={pulse.agentFindings.length}
      />
      <main className={styles.main}>
        {notice && (
          <div role="status" className={notice.tone === "crit" ? styles.noticeCrit : styles.notice}>
            <span className={styles.noticeText}>{notice.text}</span>
            {notice.rescan && (
              <button type="button" className={`${ui.btn} ${ui.btnSmall}`} onClick={rescanEverything}>
                Re-scan every file
              </button>
            )}
            <button type="button" className={styles.noticeClose} aria-label="Dismiss" onClick={() => setNotice(null)}>
              <X size={16} aria-hidden />
            </button>
          </div>
        )}
        {view === "overview" && (
          <OverviewView pulse={pulse} onRunReview={runReview} onFullAudit={runFullAudit} onOpenReview={openReview} />
        )}
        {view === "live" && (
          <LiveRunView pulse={pulse} onRunReview={runReview} onFullAudit={runFullAudit} onOpenFindings={() => setView("findings")} />
        )}
        {view === "findings" && (
          <FindingsView
            pulse={pulse}
            onOpenRepair={(index) => {
              setRepairFocus(index);
              setView("repairs");
            }}
          />
        )}
        {view === "repairs" && <RepairsView key={repairFocus ?? "all"} pulse={pulse} focus={repairFocus} />}
        {view === "incidents" && <IncidentsView />}
        {view === "settings" && <SettingsView isConnected={pulse.isConnected} />}
      </main>
    </div>
  );
}
