"use client";

import { useEffect, useMemo, useState } from "react";
import { Play, ScanSearch } from "lucide-react";
import { PageHeader } from "../ui/PageHeader";
import { getOrchestratorUrl } from "../../lib/config";
import { agentLabel, duration, sourceLabel, timeAgo } from "../../lib/format";
import { usePushHook } from "../../lib/hook";
import type { ReviewSummary, usePulseSocket } from "../../lib/socket";
import ui from "../ui/ui.module.css";
import styles from "./Overview.module.css";

type Pulse = ReturnType<typeof usePulseSocket>;

interface HookSettings {
  auto_review_push?: boolean;
  block_push?: boolean;
  static_analysis?: boolean;
}

export function OverviewView({
  pulse,
  onRunReview,
  onFullAudit,
  onOpenReview,
}: {
  pulse: Pulse;
  onRunReview: () => void;
  onFullAudit: () => void;
  onOpenReview: (reviewId: string) => void;
}) {
  const { reviewHistory, metrics, agentFindings, staticAnalysis, currentReview, isConnected } = pulse;
  const [settings, setSettings] = useState<HookSettings | null>(null);

  useEffect(() => {
    if (!isConnected) return;
    fetch(`${getOrchestratorUrl()}/api/settings`)
      .then((r) => r.json())
      .then(setSettings)
      .catch(() => setSettings(null));
  }, [isConnected]);

  const hookMissing = usePushHook(isConnected) === false;
  const last = reviewHistory[0];
  const lastFindings = last ? last.critical + last.warning + last.info : 0;
  const isActive = currentReview?.isActive ?? false;

  const byAgent = useMemo(() => {
    const counts: Record<string, number> = {};
    for (const f of agentFindings) counts[f.agent] = (counts[f.agent] || 0) + 1;
    return Object.entries(counts).sort((a, b) => b[1] - a[1]);
  }, [agentFindings]);

  return (
    <div className={ui.page}>
      <PageHeader crumb="this project" title="Overview">
        <button type="button" className={ui.btn} onClick={onFullAudit} disabled={isActive || !isConnected}>
          <ScanSearch size={16} aria-hidden /> Full audit
        </button>
        <button type="button" className={ui.btnPrimary} onClick={onRunReview} disabled={isActive || !isConnected}>
          <Play size={16} aria-hidden /> Review my changes
        </button>
      </PageHeader>

      <section aria-label="Status" className={styles.stats}>
        <div className={styles.stat}>
          <div className={ui.label}>Pre-push hook</div>
          <div className={styles.statValue} style={{ color: !settings?.auto_review_push ? "var(--text-dim)" : hookMissing ? "var(--warn)" : "var(--ok)" }}>
            {settings == null ? "—" : !settings.auto_review_push ? "Off" : hookMissing ? "Not installed" : "On"}
          </div>
          <div className={styles.statNote}>
            {settings == null
              ? "Settings unavailable while offline"
              : settings.auto_review_push && hookMissing
              ? "Run `pulse hooks install` once in this project"
              : settings.auto_review_push
                ? settings.block_push
                  ? "Asks before pushing when issues are found"
                  : "Reviews every push without stopping it"
                : "Turn it on in Settings to review every push"}
          </div>
        </div>

        <div className={styles.stat}>
          <div className={ui.label}>Last review</div>
          <div className={styles.statValue} style={{ color: verdictColor(last) }}>{last ? verdict(last) : isActive ? "Running…" : "None yet"}</div>
          <div className={styles.statNote}>
            {last && last.status === "cancelled" ? (
              `Stopped ${timeAgo(last.completedAt)}`
            ) : last ? (
              <>
                {lastFindings} finding(s) · {timeAgo(last.completedAt)} ·{" "}
                <button type="button" className={`${ui.btnQuiet} ${ui.btnSmall}`} style={{ height: 24, padding: "0 6px", color: "var(--accent)" }} onClick={() => onOpenReview(last.reviewId)}>
                  Open
                </button>
              </>
            ) : (
              "Run a review to see results here"
            )}
          </div>
        </div>

        <div className={styles.stat}>
          <div className={ui.label}>Static analysis</div>
          <div className={styles.statValue}>
            {settings?.static_analysis === false ? "Off" : staticAnalysis ? `${staticAnalysis.findings_count} signal(s)` : "On"}
          </div>
          <div className={styles.statNote}>
            {staticAnalysis
              ? `${staticAnalysis.tools_run.join(", ") || "no tools"} · ${staticAnalysis.files_scanned} file(s)`
              : "ruff, bandit, secrets and syntax checks"}
            {staticAnalysis && staticAnalysis.tools_unavailable.length > 0 && ` · missing: ${staticAnalysis.tools_unavailable.join(", ")}`}
          </div>
        </div>

        <div className={styles.stat}>
          <div className={ui.label}>Tokens this session</div>
          <div className={styles.statValue}>{metrics.totalTokens.toLocaleString()}</div>
          <div className={styles.statNote}>
            {metrics.model ?? "No LLM calls yet"}
            {metrics.totalTokens > 0 && ` · ${metrics.inputTokens.toLocaleString()} in / ${metrics.outputTokens.toLocaleString()} out`}
          </div>
        </div>
      </section>

      <div className={styles.row}>
        <section aria-label="Findings per review" className={`${ui.card} ${ui.cardPad}`} style={{ flex: "3 1 480px", minWidth: 0, display: "flex", flexDirection: "column", gap: 16 }}>
          <div style={{ display: "flex", flexWrap: "wrap", gap: 16, alignItems: "baseline" }}>
            <h2 className={ui.cardTitle} style={{ flex: 1 }}>Findings per review</h2>
            <div className={styles.legend}>
              <span><span className={styles.swatch} style={{ background: "var(--crit)" }} />Critical</span>
              <span><span className={styles.swatch} style={{ background: "var(--warn)" }} />Warning</span>
              <span><span className={styles.swatch} style={{ background: "var(--info)" }} />Info</span>
            </div>
          </div>
          <FindingsChart history={reviewHistory} />
        </section>

        <section aria-label="Open findings by agent" className={`${ui.card} ${ui.cardPad}`} style={{ flex: "2 1 300px", minWidth: 0, display: "flex", flexDirection: "column", gap: 14 }}>
          <h2 className={ui.cardTitle}>Open findings by agent</h2>
          {byAgent.length === 0 ? (
            <p className={ui.muted} style={{ fontSize: 13 }}>
              {!currentReview && lastFindings > 0 ? "Open the last review to see its findings here." : "No open findings."}
            </p>
          ) : (
            byAgent.map(([agent, n]) => (
              <div key={agent} className={styles.agentRow}>
                <div style={{ display: "flex", justifyContent: "space-between", fontSize: 14 }}>
                  <span>{agentLabel(agent)}</span>
                  <span className={ui.mono}>{n}</span>
                </div>
                <div className={styles.track}>
                  <div className={styles.fill} style={{ width: `${(n / agentFindings.length) * 100}%` }} />
                </div>
              </div>
            ))
          )}
          {pulse.suppressedCount > 0 && (
            <p className={ui.muted} style={{ fontSize: 13, borderTop: "1px solid var(--border)", paddingTop: 12 }}>
              {pulse.suppressedCount} finding(s) suppressed by pulse-ignore or earlier false-positive marks.
            </p>
          )}
        </section>
      </div>

      <section aria-label="Recent reviews" className={ui.card} style={{ padding: "8px 6px 6px" }}>
        <div style={{ display: "flex", flexWrap: "wrap", gap: 8, alignItems: "baseline", padding: "12px 14px 8px" }}>
          <h2 className={ui.cardTitle} style={{ flex: 1 }}>Recent reviews</h2>
          <span className={ui.muted} style={{ fontSize: 12 }}>saved on this machine in .pulse/history</span>
        </div>
        {reviewHistory.length === 0 ? (
          <p className={ui.muted} style={{ fontSize: 13, padding: "4px 14px 14px" }}>
            Every review — from the dashboard, `pulse review` or a git push — is listed here.
          </p>
        ) : (
          <div style={{ overflowX: "auto" }}>
            <table className={styles.table}>
              <thead>
                <tr>
                  <th>Review</th>
                  <th>Trigger</th>
                  <th>When</th>
                  <th>Duration</th>
                  <th>Findings</th>
                  <th>Result</th>
                  <th><span className="sr-only">Open</span></th>
                </tr>
              </thead>
              <tbody>
                {reviewHistory.slice(0, 15).map((r, i) => (
                  <tr key={`${r.reviewId}-${i}`}>
                    <td className={ui.mono} style={{ color: "var(--accent)" }}>{r.reviewId.slice(0, 8)}</td>
                    <td>{sourceLabel(r.source)}</td>
                    <td className={ui.muted}>{timeAgo(r.completedAt)}</td>
                    <td className={ui.muted}>{duration(r.durationSeconds)}</td>
                    <td className={ui.mono}>
                      <span style={{ color: "var(--crit)" }}>{r.critical}</span> · <span style={{ color: "var(--warn)" }}>{r.warning}</span> ·{" "}
                      <span style={{ color: "var(--info)" }}>{r.info}</span>
                    </td>
                    <td style={{ color: verdictColor(r) }}>{verdict(r)}</td>
                    <td style={{ textAlign: "right" }}>
                      {r.status !== "cancelled" && (r.saved || r.reviewId === pulse.currentReview?.reviewId) && (
                        <button
                          type="button"
                          className={`${ui.btnQuiet} ${ui.btnSmall}`}
                          style={{ color: "var(--accent)" }}
                          onClick={() => onOpenReview(r.reviewId)}
                          aria-label={`Open review ${r.reviewId.slice(0, 8)}`}
                        >
                          Open
                        </button>
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>
    </div>
  );
}

function verdict(r: ReviewSummary): string {
  if (r.status === "cancelled") return "Cancelled";
  if (r.agentErrors) return "Incomplete";
  if (r.critical) return "Critical findings";
  return "Passed";
}

function verdictColor(r?: ReviewSummary): string {
  if (!r) return "var(--text)";
  if (r.status === "cancelled") return "var(--text-dim)";
  if (r.agentErrors) return "var(--warn)";
  return r.critical ? "var(--crit)" : "var(--ok)";
}

function FindingsChart({ history }: { history: ReviewSummary[] }) {
  const items = history.filter((r) => r.status !== "cancelled").slice(0, 12).reverse(); // oldest → newest, left → right
  if (items.length === 0) {
    return <p className={ui.muted} style={{ fontSize: 13 }}>No reviews yet.</p>;
  }
  const max = Math.max(1, ...items.map((r) => r.critical + r.warning + r.info));
  const h = (n: number) => `${(n / max) * 170}px`;
  return (
    <div
      className={styles.chart}
      role="img"
      aria-label={`Findings in the last ${items.length} review(s): ${items.map((r) => r.critical + r.warning + r.info).join(", ")}`}
    >
      {items.map((r, i) => (
        <div key={i} className={styles.bar} title={`${r.critical} critical, ${r.warning} warning, ${r.info} info`}>
          {r.critical > 0 && <div className={styles.seg} style={{ height: h(r.critical), background: "var(--crit)" }} />}
          {r.warning > 0 && <div className={styles.seg} style={{ height: h(r.warning), background: "var(--warn)" }} />}
          {r.info > 0 && <div className={styles.seg} style={{ height: h(r.info), background: "var(--info)" }} />}
        </div>
      ))}
    </div>
  );
}
