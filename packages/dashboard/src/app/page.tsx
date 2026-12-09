"use client";

import { useCallback, useState } from "react";
import { Sidebar, type ViewId } from "../components/shell/Sidebar";
import { NeuralGraph } from "../components/NeuralGraph/NeuralGraph";
import { FindingsPanel } from "../components/Findings/FindingsPanel";
import { RepairPanel } from "../components/RepairPanel/RepairPanel";
import { SettingsPanel } from "../components/Settings/SettingsPanel";
import { MetricsPanel } from "../components/Metrics/MetricsPanel";
import { getOrchestratorUrl } from "../lib/config";
import { usePulseSocket } from "../lib/socket";
import styles from "./page.module.css";

export default function Dashboard() {
  const [view, setView] = useState<ViewId>("overview");
  const pulse = usePulseSocket();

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
        {view === "overview" && <MetricsPanel metrics={pulse.metrics} />}
        {view === "live" && (
          <div style={{ height: "100vh" }}>
            <NeuralGraph agentStates={pulse.agentStates} isReviewActive={pulse.currentReview?.isActive ?? false} />
          </div>
        )}
        {view === "findings" && <FindingsPanel findings={pulse.latestFindings} reviewId={pulse.currentReviewId} />}
        {view === "repairs" && (
          <RepairPanel repairs={pulse.latestRepairs} reviewId={pulse.currentReviewId} reviewSource={pulse.currentReview?.source || "cli"} />
        )}
        {view === "settings" && <SettingsPanel />}
      </main>
    </div>
  );
}
