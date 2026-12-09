"use client";

import { useCallback, useState } from "react";
import { Sidebar, type ViewId } from "../components/shell/Sidebar";
import { LiveRunView } from "../components/views/LiveRunView";
import { FindingsView } from "../components/views/FindingsView";
import { RepairsView } from "../components/views/RepairsView";
import { SettingsView } from "../components/views/SettingsView";
import { OverviewView } from "../components/views/OverviewView";
import { getOrchestratorUrl } from "../lib/config";
import { usePulseSocket } from "../lib/socket";
import styles from "./page.module.css";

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

  const runReview = useCallback(async () => {
    setView("live");
    await fetch(`${getOrchestratorUrl()}/api/review`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({}),
    });
  }, []);

  const runFullAudit = useCallback(async () => {
    setView("live");
    await fetch(`${getOrchestratorUrl()}/api/review/full`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ force: false }),
    });
  }, []);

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
        {view === "settings" && <SettingsView isConnected={pulse.isConnected} />}
      </main>
    </div>
  );
}
