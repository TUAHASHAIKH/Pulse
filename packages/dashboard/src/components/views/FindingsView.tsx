"use client";

import { useMemo, useState } from "react";
import { AlertCircle, CheckCircle2, Copy, Flag, ShieldCheck, Wrench } from "lucide-react";
import { EmptyState, PageHeader } from "../ui/PageHeader";
import { getOrchestratorUrl } from "../../lib/config";
import { agentLabel, duration, sourceLabel, timeAgo } from "../../lib/format";
import { repairCovers, type AgentFinding, type usePulseSocket } from "../../lib/socket";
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
  const { agentFindings, currentReview, suppressedCount, latestRepairs, repairsRunning } = pulse;
  // Findings the pipeline removed (low confidence, limits, wrong lines), so
  // nothing disappears without a trace
  const filteredByReason = useMemo(() => {
    const by: Record<string, number> = {};
    for (const r of currentReview?.results || []) {
      for (const [reason, n] of Object.entries(r.filtered || {})) by[reason] = (by[reason] || 0) + n;
    }
    return by;
  }, [currentReview?.results]);
  const filteredTotal = Object.values(filteredByReason).reduce((a, b) => a + b, 0);
  const filteredDetail = Object.entries(filteredByReason)
    .sort((a, b) => b[1] - a[1])
    .map(([reason, n]) => `${n} ${reason}`)
    .join(", ");
  const [agentFilter, setAgentFilter] = useState<string>("all");
  const [severityFilter, setSeverityFilter] = useState<string>("all");
  const [fileFilter, setFileFilter] = useState<string>("all");
  const [selected, setSelected] = useState<number | null>(null);

  const agents = useMemo(() => Array.from(new Set(agentFindings.map((f) => f.agent))), [agentFindings]);
  const files = useMemo(() => Array.from(new Set(agentFindings.map((f) => f.file))).sort(), [agentFindings]);
  // A filter whose value is gone after a new review counts as "all"
  const agentF = agentFilter === "all" || agents.includes(agentFilter) ? agentFilter : "all";
  const fileF = fileFilter === "all" || files.includes(fileFilter) ? fileFilter : "all";
  const visible = useMemo(
    () =>
      agentFindings.filter(
        (f) =>
          (agentF === "all" || f.agent === agentF) &&
          (severityFilter === "all" || f.severity === severityFilter) &&
          (fileF === "all" || f.file === fileF)
      ),
    [agentFindings, agentF, severityFilter, fileF]
  );
  const filtering = agentF !== "all" || severityFilter !== "all" || fileF !== "all";

  /* Group by file; files with the worst findings first */
  const groups = useMemo(() => {
    const map = new Map<string, AgentFinding[]>();
    for (const f of visible) map.set(f.file, [...(map.get(f.file) || []), f]);
    const worst = (list: AgentFinding[]) => Math.max(...list.map((f) => SEV_RANK[f.severity] || 0));
    return Array.from(map.entries())
      .map(([file, list]) => [file, [...list].sort((a, b) => (SEV_RANK[b.severity] || 0) - (SEV_RANK[a.severity] || 0) || a.line - b.line)] as const)
      .sort((a, b) => worst(b[1]) - worst(a[1]) || a[0].localeCompare(b[0]));
  }, [visible]);

  /* The selection, or the first (worst) visible finding when there is none */
  const ordered = groups.flatMap(([, list]) => list);
  const finding = ordered.find((f) => f.index === selected) ?? ordered[0] ?? null;
  const counts = {
    critical: agentFindings.filter((f) => f.severity === "critical").length,
    warning: agentFindings.filter((f) => f.severity === "warning").length,
    info: agentFindings.filter((f) => f.severity === "info").length,
  };
  const agentErrors = (currentReview?.results || []).filter((r) => r.error);
  const totalSeconds = Math.max(0, ...(currentReview?.results || []).map((r) => r.duration_seconds || 0));

  /* A review that failed or was cancelled found nothing because it never finished: not "clean" */
  const stopped = currentReview?.error ? "Review failed" : currentReview?.cancelled ? "Review cancelled" : null;

  if (!currentReview || (agentFindings.length === 0 && (stopped || !currentReview.completedAt))) {
    return (
      <div className={ui.page}>
        <PageHeader title="Findings" />
        <div className={ui.card}>
          <EmptyState icon={<ShieldCheck size={24} aria-hidden />} title={stopped ?? (currentReview?.isActive ? "Review in progress" : "No findings yet")}>
            {stopped
              ? currentReview?.error ?? "It was stopped before it finished, so this code has not been checked."
              : currentReview?.isActive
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
        crumb={`review ${currentReview.reviewId.slice(0, 8)} · ${sourceLabel(currentReview.source)}${currentReview.saved ? ` · saved ${timeAgo(currentReview.completedAt ?? 0)}` : ""}`}
        title="Findings"
        meta={
          <>
            <span>{agentFindings.length} finding(s)</span>
            <span>{(currentReview.results || []).length} agent(s)</span>
            {totalSeconds > 0 && <span>{duration(totalSeconds)}</span>}
            {filteredTotal > 0 && (
              <span title={`Reported by the agents but removed by Pulse: ${filteredDetail}`}>
                {filteredTotal} filtered out ({filteredDetail})
              </span>
            )}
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
                <button key={a} type="button" className={agentF === a ? ui.chipActive : ui.chip} aria-pressed={agentF === a} onClick={() => setAgentFilter(a)}>
                  {agentLabel(a)} {agentFindings.filter((f) => f.agent === a).length}
                </button>
              ))}
            </div>
            <div className={styles.filters} role="group" aria-label="Filter by severity">
              {(["all", "critical", "warning", "info"] as const).map((s) => (
                <button key={s} type="button" className={severityFilter === s ? ui.chipActive : ui.chip} aria-pressed={severityFilter === s} onClick={() => setSeverityFilter(s)}>
                  {s !== "all" && <span className={ui[`dot${s}`]} aria-hidden />}
                  {s === "all" ? "Any severity" : `${s[0].toUpperCase()}${s.slice(1)} ${counts[s]}`}
                </button>
              ))}
            </div>
            {files.length > 1 && (
              <div className={styles.filters}>
                <label className={styles.fileFilter}>
                  <span>File</span>
                  <select value={fileF} onChange={(e) => setFileFilter(e.target.value)} aria-label="Filter by file">
                    <option value="all">All files ({files.length})</option>
                    {files.map((f) => (
                      <option key={f} value={f}>
                        {f} ({agentFindings.filter((x) => x.file === f).length})
                      </option>
                    ))}
                  </select>
                </label>
              </div>
            )}
            {filtering && groups.length === 0 && (
              <div className={styles.noMatch} role="status">
                No findings match these filters.{" "}
                <button type="button" className={ui.btnQuiet} onClick={() => { setAgentFilter("all"); setSeverityFilter("all"); setFileFilter("all"); }}>
                  Clear filters
                </button>
              </div>
            )}
            {groups.map(([file, list]) => (
              <div key={file}>
                <div className={styles.file}>{file}</div>
                {list.map((f) => (
                  <button
                    key={f.index}
                    type="button"
                    className={f.index === finding?.index ? styles.itemActive : styles.item}
                    aria-pressed={f.index === finding?.index}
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
              repairStatus={latestRepairs.find((r) => repairCovers(r, finding.index))?.status}
              repairing={repairsRunning.has(finding.index)}
              canRepair={!currentReview.isActive && !currentReview.cancelled}
              onOpenRepair={() => onOpenRepair(finding.index)}
              related={finding.related_group ? agentFindings.filter((f) => f.related_group === finding.related_group && f.index !== finding.index) : []}
              onSelect={setSelected}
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
  repairStatus,
  repairing,
  canRepair,
  onOpenRepair,
  related,
  onSelect,
}: {
  finding: AgentFinding;
  reviewId: string;
  repairStatus?: string;
  repairing: boolean;
  canRepair: boolean;
  onOpenRepair: () => void;
  related: AgentFinding[];
  onSelect: (index: number) => void;
}) {
  const hasRepair = repairStatus !== undefined;
  // a skipped repair can be tried again too, e.g. after the file was changed back
  const repairFailed = repairStatus === "failed" || repairStatus === "skipped";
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

  const [repairNote, setRepairNote] = useState<string | null>(null);
  const requestRepair = async () => {
    setNote(null);
    try {
      const res = await fetch(`${getOrchestratorUrl()}/api/repair`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ review_id: reviewId, finding_index: finding.index }),
      });
      const data = await res.json();
      setRepairNote(data.message || (data.success ? "Repair started" : "Could not start the repair"));
    } catch (err) {
      setRepairNote(`Could not reach the orchestrator: ${err}`);
    }
  };
  // The repair note only matters until the repair shows up
  const shownNote = note ?? (repairNote && (repairing || !hasRepair) ? repairNote : null);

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
        {(finding.also_reported_by?.length ?? 0) > 0 && (
          <span className={ui.pill} title="These agents reported the same issue; their copies were removed as duplicates">
            Also found by {finding.also_reported_by!.map(agentLabel).join(", ")}
          </span>
        )}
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

      {related.length > 0 && (
        <div className={styles.related}>
          <div className={styles.blockLabel}>Also on these lines · fixed together in one patch</div>
          {related.map((r) => (
            <button key={r.index} type="button" className={styles.relatedItem} onClick={() => onSelect(r.index)}>
              <span className={ui[`dot${r.severity}`]} aria-label={r.severity} />
              <span>{r.title}</span>
              <span className={styles.lineNo}>{agentLabel(r.agent)} · L{r.line}</span>
            </button>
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
          <button type="button" className={repairFailed ? ui.btn : ui.btnPrimary} onClick={onOpenRepair}>
            <Wrench size={16} aria-hidden /> View repair
          </button>
        )}
        {repairing ? (
          <button type="button" className={ui.btnPrimary} disabled>
            <Wrench size={16} aria-hidden /> Repairing in sandbox…
          </button>
        ) : (
          canRepair &&
          (!hasRepair || repairFailed) && (
            <button
              type="button"
              className={hasRepair ? ui.btn : ui.btnPrimary}
              onClick={requestRepair}
              title="Write a fix and test it in a Docker sandbox"
            >
              <Wrench size={16} aria-hidden /> {repairFailed ? "Try repair again" : "Repair in sandbox"}
            </button>
          )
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
      {shownNote && (
        <div className={styles.note} role="status">
          {shownNote}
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
