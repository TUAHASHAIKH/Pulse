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
import { send } from "../lib/api";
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

  // Why a review request ended without running a review (nothing changed, error, ...)
  const [notice, setNotice] = useState<Notice | null>(null);

  /** Show a review's findings (or repairs): the one on screen, or load it from .pulse/history. */
  const openReview = useCallback(
    async (reviewId: string, page: ViewId = "findings") => {
      if (reviewId === currentReview?.reviewId || (await loadSavedReview(reviewId))) setView(page);
      else setNotice({ tone: "crit", text: "This review could not be opened. Is Pulse still running, and its file still in .pulse/history?" });
    },
    [currentReview?.reviewId, loadSavedReview]
  );

  const startReview = useCallback(async (path: string, body: object) => {
    setNotice(null);
    setView("live");
    const { ok, message, data } = await send<{ review_id?: string; scan_stats?: unknown }>("POST", path, body);
    if (!ok) {
      setNotice({ tone: "crit", text: message });
    } else if (!data?.review_id && message) {
      // nothing was reviewed: e.g. a full audit with every file unchanged
      setNotice({ tone: "info", text: message.replace(/ Use force=true to re-scan everything\.?/, ""), rescan: Boolean(data?.scan_stats) });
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
            onOpenReview={openReview}
          />
        )}
        {view === "repairs" && <RepairsView key={repairFocus ?? "all"} pulse={pulse} focus={repairFocus} onOpenReview={(reviewId) => openReview(reviewId, "repairs")} />}
        {view === "incidents" && <IncidentsView />}
        {view === "settings" && <SettingsView isConnected={pulse.isConnected} />}
      </main>
    </div>
  );
}
