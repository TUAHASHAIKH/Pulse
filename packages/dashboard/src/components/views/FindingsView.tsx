"use client";

import { useEffect, useMemo, useState } from "react";
import { AlertCircle, CheckCircle2, Copy, Flag, ShieldCheck, Wrench } from "lucide-react";
import { EmptyState, PageHeader } from "../ui/PageHeader";
import { getOrchestratorUrl } from "../../lib/config";
import { agentLabel, duration, sourceLabel } from "../../lib/format";
import type { AgentFinding, usePulseSocket } from "../../lib/socket";
import ui from "../ui/ui.module.css";
import styles from "./Findings.module.css";

type Pulse = ReturnType<typeof usePulseSocket>;

const SEV_RANK: Record<string, number> = { critical: 3, warning: 2, info: 1 };

export function FindingsView({
  pulse,
  onOpenRepair,
}: {
  pulse: Pulse;
  onOpenRepair: (findingIndex: number) => void;
}) {
  const { agentFindings, currentReview, suppressedCount, latestRepairs } = pulse;
  const [agentFilter, setAgentFilter] = useState<string>("all");
  const [selected, setSelected] = useState<number | null>(null);

  const agents = useMemo(() => Array.from(new Set(agentFindings.map((f) => f.agent))), [agentFindings]);
  const visible = useMemo(
    () => agentFindings.filter((f) => agentFilter === "all" || f.agent === agentFilter),
    [agentFindings, agentFilter]
  );

  /* Group by file; files with the worst findings first */
  const groups = useMemo(() => {
    const map = new Map<string, AgentFinding[]>();
    for (const f of visible) map.set(f.file, [...(map.get(f.file) || []), f]);
    const worst = (list: AgentFinding[]) => Math.max(...list.map((f) => SEV_RANK[f.severity] || 0));
    return Array.from(map.entries())
      .map(([file, list]) => [file, [...list].sort((a, b) => (SEV_RANK[b.severity] || 0) - (SEV_RANK[a.severity] || 0) || a.line - b.line)] as const)
      .sort((a, b) => worst(b[1]) - worst(a[1]) || a[0].localeCompare(b[0]));
  }, [visible]);

  /* Keep a valid selection: default to the first (worst) finding */
  useEffect(() => {
    const ordered = groups.flatMap(([, list]) => list);
    if (ordered.length === 0) {
      if (selected !== null) setSelected(null);
    } else if (selected === null || !ordered.some((f) => f.index === selected)) {
      setSelected(ordered[0].index);
    }
  }, [groups, selected]);

  const finding = agentFindings.find((f) => f.index === selected) ?? null;
  const counts = {
    critical: agentFindings.filter((f) => f.severity === "critical").length,
    warning: agentFindings.filter((f) => f.severity === "warning").length,
    info: agentFindings.filter((f) => f.severity === "info").length,
  };
  const agentErrors = (currentReview?.results || []).filter((r) => r.error);
  const totalSeconds = Math.max(0, ...(currentReview?.results || []).map((r) => r.duration_seconds || 0));

  if (!currentReview || (agentFindings.length === 0 && !currentReview.completedAt)) {
    return (
      <div className={ui.page}>
        <PageHeader title="Findings" />
        <div className={ui.card}>
          <EmptyState icon={<ShieldCheck size={24} aria-hidden />} title={currentReview?.isActive ? "Review in progress" : "No findings yet"}>
            {currentReview?.isActive
              ? "Findings appear here when the agents finish."
              : "Run a review to see security, performance and code-quality findings for your changes."}
          </EmptyState>
        </div>
      </div>
    );
  }

  return (
    <div className={ui.page}>
      <PageHeader
        crumb={`review ${currentReview.reviewId.slice(0, 8)} · ${sourceLabel(currentReview.source)}`}
        title="Findings"
        meta={
          <>
            <span>{agentFindings.length} finding(s)</span>
            <span>{(currentReview.results || []).length} agent(s)</span>
            {totalSeconds > 0 && <span>{duration(totalSeconds)}</span>}
          </>
        }
      />

      <section aria-label="Verdict" className={counts.critical ? styles.verdictCrit : styles.verdict}>
        <div className={styles.verdictText}>
          {counts.critical ? (
            <AlertCircle size={22} color="var(--crit)" aria-hidden />
          ) : (
            <CheckCircle2 size={22} color="var(--ok)" aria-hidden />
          )}
          <div>
            <div className={styles.verdictTitle}>
              {counts.critical
                ? `${counts.critical} critical finding${counts.critical > 1 ? "s" : ""} need attention`
                : agentFindings.length
                  ? "No critical findings"
                  : "Clean — nothing found"}
            </div>
            <div className={styles.verdictSub}>
              {counts.critical
                ? "Fix them, use a verified repair, or mark false positives so they stop coming back."
                : "Warnings and info are worth a look but won't block a push."}
            </div>
          </div>
        </div>
        <div className={styles.counts}>
          <div><div className={styles.countNum} style={{ color: "var(--crit)" }}>{counts.critical}</div>Critical</div>
          <div><div className={styles.countNum} style={{ color: "var(--warn)" }}>{counts.warning}</div>Warning</div>
          <div><div className={styles.countNum} style={{ color: "var(--info)" }}>{counts.info}</div>Info</div>
          <div><div className={styles.countNum} style={{ color: "var(--text-ghost)" }}>{suppressedCount}</div>Suppressed</div>
        </div>
      </section>

      {agentErrors.map((r) => (
        <div key={r.agent_name} className={styles.errorBox} role="alert">
          <strong>{agentLabel(r.agent_name)} agent did not complete.</strong> {r.error} — its findings are missing from this review.
        </div>
      ))}

      {agentFindings.length > 0 && (
        <div className={styles.layout}>
          <section aria-label="Findings list" className={`${ui.card} ${styles.list}`}>
            <div className={styles.filters} role="group" aria-label="Filter by agent">
              <button type="button" className={agentFilter === "all" ? ui.chipActive : ui.chip} aria-pressed={agentFilter === "all"} onClick={() => setAgentFilter("all")}>
                All {agentFindings.length}
              </button>
              {agents.map((a) => (
                <button key={a} type="button" className={agentFilter === a ? ui.chipActive : ui.chip} aria-pressed={agentFilter === a} onClick={() => setAgentFilter(a)}>
                  {agentLabel(a)} {agentFindings.filter((f) => f.agent === a).length}
                </button>
              ))}
            </div>
            {groups.map(([file, list]) => (
              <div key={file}>
                <div className={styles.file}>{file}</div>
                {list.map((f) => (
                  <button
                    key={f.index}
                    type="button"
                    className={f.index === selected ? styles.itemActive : styles.item}
                    aria-pressed={f.index === selected}
                    onClick={() => setSelected(f.index)}
                  >
                    <span className={ui[`dot${f.severity}`]} aria-label={f.severity} />
                    <span className={styles.itemTitle}>{f.title}</span>
                    {f.source === "static" && <span className={ui.pill}>{(f.rule_id || "static").split(":")[0]}</span>}
                    <span className={styles.lineNo}>L{f.line}</span>
                  </button>
                ))}
              </div>
            ))}
          </section>

          {finding && (
            <FindingDetail
              key={finding.index}
              finding={finding}
              reviewId={currentReview.reviewId}
              hasRepair={latestRepairs.some((r) => r.finding_index === finding.index)}
              onOpenRepair={() => onOpenRepair(finding.index)}
            />
          )}
        </div>
      )}
    </div>
  );
}

/* ─── Detail panel ─── */

function FindingDetail({
  finding,
  reviewId,
  hasRepair,
  onOpenRepair,
}: {
  finding: AgentFinding;
  reviewId: string;
  hasRepair: boolean;
  onOpenRepair: () => void;
}) {
  const [note, setNote] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const copy = async (text: string, what: string) => {
    try {
      await navigator.clipboard.writeText(text);
      setNote(`${what} copied`);
    } catch {
      setNote("Copy failed — your browser blocked clipboard access");
    }
  };

  const markFalsePositive = async () => {
    setBusy(true);
    try {
      const res = await fetch(`${getOrchestratorUrl()}/api/feedback/false-positive`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          review_id: reviewId,
          agent_name: finding.agent,
          file: finding.file,
          line: finding.line,
          title: finding.title,
          category: finding.category,
          evidence: finding.evidence ?? "",
        }),
      });
      const data = await res.json();
      setNote(data.success ? "Marked as a false positive — Pulse won't report it again" : data.message || "Could not save");
    } catch (err) {
      setNote(`Could not save: ${err}`);
    } finally {
      setBusy(false);
    }
  };

  const evidence = (finding.evidence || "").split("\n").filter((l) => l.trim() !== "");
  const fix = (finding.suggested_fix || "").replace(/\s+$/, "");
  const fixLines = fix ? fix.split("\n") : [];
  const fixIsDiff = fixLines.some((l) => /^[+-]/.test(l));
  const source =
    finding.source === "static"
      ? `static · ${finding.rule_id ?? "tool"}`
      : finding.rule_id
        ? `LLM + ${finding.rule_id.replace(":", " ")}`
        : "LLM";

  return (
    <article aria-label="Finding detail" className={`${ui.card} ${styles.detail}`}>
      <div className={styles.tags}>
        <span className={styles[`sev${finding.severity}`]}>{finding.severity}</span>
        <span className={ui.pill}>{agentLabel(finding.agent)} · {finding.category}</span>
        {finding.confidence != null && <span className={ui.pill}>Confidence {Math.round(finding.confidence * 100)}%</span>}
        <span className={ui.pill}>{source}</span>
      </div>

      <div>
        <h2 className={styles.detailTitle}>{finding.title}</h2>
        <div className={styles.location}>
          {finding.file}:{finding.line}
        </div>
      </div>

      {evidence.length > 0 && (
        <div className={ui.code} aria-label="Flagged code">
          {evidence.map((l, i) => (
            <div key={i} className={styles.flagged}>
              {l.replace(/^\+/, "")}
            </div>
          ))}
        </div>
      )}

      {finding.explanation && (
        <p className={styles.prose}>
          <strong>Why it matters. </strong>
          {finding.explanation}
        </p>
      )}

      {fix && (
        <div className={ui.code} aria-label="Suggested fix">
          <div className={styles.blockLabel}>Suggested fix</div>
          {fixLines.map((l, i) => (
            <div key={i} className={fixIsDiff ? (l.startsWith("+") ? ui.codeAdd : l.startsWith("-") ? ui.codeDel : ui.codeLine) : ui.codeLine}>
              {l || " "}
            </div>
          ))}
        </div>
      )}

      <div className={styles.actions}>
        {hasRepair && (
          <button type="button" className={ui.btnPrimary} onClick={onOpenRepair}>
            <Wrench size={16} aria-hidden /> View repair
          </button>
        )}
        {fix && (
          <button type="button" className={ui.btn} onClick={() => copy(stripDiff(fix, fixIsDiff), "Fix")}>
            <Copy size={16} aria-hidden /> Copy fix
          </button>
        )}
        <button type="button" className={ui.btn} onClick={() => copy(ignoreComment(finding), "pulse-ignore comment")}>
          <Copy size={16} aria-hidden /> Copy pulse-ignore
        </button>
        <button type="button" className={ui.btnQuiet} style={{ marginLeft: "auto" }} onClick={markFalsePositive} disabled={busy}>
          <Flag size={16} aria-hidden /> {busy ? "Saving…" : "Mark false positive"}
        </button>
      </div>
      {note && (
        <div className={styles.note} role="status">
          {note}
        </div>
      )}
    </article>
  );
}

/** Keep the new side of a diff-style fix. */
function stripDiff(fix: string, isDiff: boolean): string {
  if (!isDiff) return fix;
  return fix
    .split("\n")
    .filter((l) => !l.startsWith("-"))
    .map((l) => l.replace(/^\+/, ""))
    .join("\n");
}

/** A pulse-ignore comment in the file's comment syntax. */
function ignoreComment(f: AgentFinding): string {
  const ext = f.file.split(".").pop()?.toLowerCase() ?? "";
  const hash = ["py", "rb", "sh", "yaml", "yml", "toml", "r", "pl", "ps1", "dockerfile", "env"];
  const dash = ["sql", "lua", "hs"];
  const lead = hash.includes(ext) ? "#" : dash.includes(ext) ? "--" : "//";
  return `${lead} pulse-ignore[${f.category}]`;
}
