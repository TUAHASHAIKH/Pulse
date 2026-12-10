"use client";

import { useState } from "react";
import { CheckCheck, FolderOpen, GitBranch, MessageSquare, RefreshCw, Wrench } from "lucide-react";
import { EmptyState, PageHeader } from "../ui/PageHeader";
import { getOrchestratorUrl } from "../../lib/config";
import { duration, sourceLabel } from "../../lib/format";
import { repairCovers, type RepairResult, type usePulseSocket } from "../../lib/socket";
import ui from "../ui/ui.module.css";
import styles from "./Repairs.module.css";

type Pulse = ReturnType<typeof usePulseSocket>;

const STATUS: Record<RepairResult["status"], { label: string; className: string }> = {
  succeeded: { label: "Verified", className: ui.pillOk },
  unverified: { label: "Not verified", className: ui.pillWarn },
  failed: { label: "Failed", className: ui.pillCrit },
  running: { label: "Running", className: ui.pillAccent },
  pending: { label: "Waiting", className: ui.pill },
  skipped: { label: "Skipped", className: ui.pill },
};

export function RepairsView({ pulse, focus }: { pulse: Pulse; focus: number | null }) {
  const { latestRepairs, currentReview, agentStates } = pulse;
  // page.tsx remounts this view (key) when `focus` changes
  const [selected, setSelected] = useState<number | null>(focus);

  /* Repairs still running: results only arrive with review_completed */
  const running = Boolean(currentReview?.isActive && agentStates.get("repair")?.status === "running");

  // `selected` is a finding index; a shared patch is found from any finding it fixes
  const repair = (selected !== null ? latestRepairs.find((r) => repairCovers(r, selected)) : undefined) ?? latestRepairs[0] ?? null;
  const fixes = (r: RepairResult) =>
    (r.finding_indices?.length ? r.finding_indices : [r.finding_index]).map(
      (i) => pulse.agentFindings.find((f) => f.index === i) ?? { index: i, title: `Finding ${i + 1}`, severity: "info" as const, file: r.finding_file, line: 0 }
    );

  return (
    <div className={ui.page}>
      <PageHeader
        crumb={currentReview ? `review ${currentReview.reviewId.slice(0, 8)} · ${sourceLabel(currentReview.source)}` : undefined}
        title="Repairs"
        meta={<span>Each fix is written by the repair agent, then tested in its own Docker sandbox before you see it.</span>}
      />

      {latestRepairs.length === 0 ? (
        <div className={ui.card}>
          <EmptyState icon={<Wrench size={24} aria-hidden />} title={running ? "Repairs in progress" : "No repairs yet"}>
            {running
              ? "Results appear here when the sandbox tests finish."
              : "Critical and warning findings above the repair confidence threshold are repaired automatically (Settings › Repairs)."}
          </EmptyState>
        </div>
      ) : (
        <>
        {currentReview && !currentReview.isActive && (
          <ApplyAllPanel key={currentReview.reviewId} reviewId={currentReview.reviewId} repairs={latestRepairs} repairsRunning={pulse.repairsRunning} />
        )}
        <div className={styles.layout}>
          <section aria-label="Repair list" className={`${ui.card} ${styles.list}`}>
            {latestRepairs.map((r) => {
              const st = STATUS[r.status] ?? STATUS.pending;
              return (
                <button
                  key={r.finding_index}
                  type="button"
                  className={r.finding_index === repair?.finding_index ? styles.itemActive : styles.item}
                  aria-pressed={r.finding_index === repair?.finding_index}
                  onClick={() => setSelected(r.finding_index)}
                >
                  <span className={styles.itemTop}>
                    <span className={styles.itemTitle}>{r.finding_title}</span>
                    <span className={st.className}>{st.label}</span>
                  </span>
                  <span className={styles.itemMeta}>
                    {r.finding_file} · {r.attempts_taken} attempt(s) · {duration(r.duration_seconds)}
                  </span>
                </button>
              );
            })}
          </section>

          {repair && (
            <RepairDetail
              key={repair.finding_index}
              repair={repair}
              fixes={fixes(repair)}
              reviewId={currentReview?.reviewId ?? ""}
              source={currentReview?.source}
            />
          )}
        </div>
        </>
      )}
    </div>
  );
}

function RepairDetail({
  repair,
  fixes,
  reviewId,
  source,
}: {
  repair: RepairResult;
  fixes: { index: number; title: string; severity: string; file: string; line: number }[];
  reviewId: string;
  source?: string;
}) {
  const [busy, setBusy] = useState(false);
  const [note, setNote] = useState<{ ok: boolean; text: string } | null>(null);
  const [stale, setStale] = useState(false);
  const st = STATUS[repair.status] ?? STATUS.pending;
  const canDeliver = Boolean(repair.patch?.trim()) && repair.status !== "failed";
  const isPr = source === "github_pr";

  const deliver = async (method: "apply-local" | "pr-comment" | "commit-branch") => {
    setBusy(true);
    setNote(null);
    try {
      const res = await fetch(`${getOrchestratorUrl()}/api/fix/${method}`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ review_id: reviewId, finding_index: repair.finding_index }),
      });
      const data = await res.json();
      setNote({ ok: Boolean(data.success), text: data.message || (data.success ? "Done" : "Failed") });
      // the file changed since this fix was written: offer to write it again
      setStale(method === "apply-local" && !data.success);
    } catch (err) {
      setNote({ ok: false, text: `Could not reach the orchestrator: ${err}` });
    } finally {
      setBusy(false);
    }
  };

  const patchLines = (repair.patch || "").split("\n");
  const fileLine = patchLines.find((l) => l.startsWith("+++ "));
  const body = patchLines.filter((l) => !l.startsWith("--- ") && !l.startsWith("+++ ") && !l.startsWith("diff --git"));

  return (
    <article aria-label="Repair detail" className={`${ui.card} ${styles.detail}`}>
      <div className={styles.detailHead}>
        <h2 className={styles.detailTitle}>{repair.finding_title}</h2>
        <span className={st.className} style={{ fontSize: 13, padding: "4px 10px" }}>
          {st.label}
          {repair.status === "succeeded" && " · tests pass"}
        </span>
      </div>

      <div className={styles.facts}>
        <div className={styles.fact} style={{ borderTopColor: "var(--accent)" }}>
          <span className={styles.factLabel}>File</span>
          <span className={styles.factValue}>{repair.finding_file}</span>
        </div>
        <div className={styles.fact}>
          <span className={styles.factLabel}>Attempts</span>
          <span className={styles.factValue}>{repair.attempts_taken}</span>
        </div>
        <div className={styles.fact}>
          <span className={styles.factLabel}>Time</span>
          <span className={styles.factValue}>{duration(repair.duration_seconds)}</span>
        </div>
        <div className={styles.fact}>
          <span className={styles.factLabel}>Confidence</span>
          <span className={styles.factValue}>{Math.round((repair.confidence || 0) * 100)}%</span>
        </div>
      </div>

      {fixes.length > 1 && (
        <div className={styles.fixes}>
          <div className={styles.factLabel}>One patch for {fixes.length} findings in the same code, so they can&apos;t conflict</div>
          <ul>
            {fixes.map((f) => (
              <li key={f.index}>
                <span className={ui[`dot${f.severity}` as keyof typeof ui] ?? ui.dot} />
                {f.title}
                {f.line > 0 && <span className={styles.itemMeta}> · L{f.line}</span>}
              </li>
            ))}
          </ul>
        </div>
      )}

      {repair.explanation && <p className={styles.prose}>{repair.explanation}</p>}

      {repair.patch?.trim() && (
        <div className={ui.code} aria-label="Patch">
          <div className={styles.fileHead}>{fileLine ? fileLine.replace(/^\+\+\+ (b\/)?/, "") : repair.finding_file}</div>
          {body.map((l, i) => (
            <div key={i} className={l.startsWith("@@") ? ui.codeHunk : l.startsWith("+") ? ui.codeAdd : l.startsWith("-") ? ui.codeDel : ui.codeLine}>
              {l || " "}
            </div>
          ))}
        </div>
      )}

      {repair.test_output && (
        <details className={styles.details} open={repair.status !== "succeeded"}>
          <summary>
            Sandbox test output ·{" "}
            <span style={{ color: repair.tests_passed ? "var(--ok)" : repair.status === "failed" ? "var(--crit)" : "var(--warn)" }}>
              {repair.tests_passed ? "passed" : repair.status === "unverified" ? "not run" : "failing"}
            </span>
          </summary>
          <div className={styles.testOutput}>{repair.test_output}</div>
        </details>
      )}

      {repair.status === "failed" && repair.error && <p className={styles.error}>{repair.error}</p>}
      {repair.status === "skipped" && (
        <p className={styles.note} role="status">
          No fix was attempted. If the issue is still there, run the review again.
        </p>
      )}

      {canDeliver && (
        <div className={styles.deliver}>
          <div className={styles.note}>
            Deliver this fix{repair.status === "unverified" && " — it wasn't tested, so review it first"}
          </div>
          <div className={styles.actions}>
            <button type="button" className={ui.btnPrimary} disabled={busy} onClick={() => deliver("apply-local")}>
              <FolderOpen size={16} aria-hidden /> Apply to working tree
            </button>
            <button
              type="button"
              className={ui.btn}
              disabled={busy || !isPr}
              title={isPr ? "Commit the fix to a new pulse/fix-* branch" : "Only for GitHub pull request reviews"}
              onClick={() => deliver("commit-branch")}
            >
              <GitBranch size={16} aria-hidden /> Commit to new branch
            </button>
            <button
              type="button"
              className={ui.btn}
              disabled={busy || !isPr}
              title={isPr ? "Post the fix as a suggestion on the pull request" : "Only for GitHub pull request reviews"}
              onClick={() => deliver("pr-comment")}
            >
              <MessageSquare size={16} aria-hidden /> Post as PR comment
            </button>
          </div>
          {!isPr && <div className={styles.note}>Branch and PR-comment delivery are available for GitHub pull request reviews.</div>}
          {note && (
            <div role="status" className={styles.note} style={{ color: note.ok ? "var(--ok)" : "var(--crit)" }}>
              {note.text}
            </div>
          )}
          {stale && (
            <div className={styles.actions}>
              <RegenerateButton reviewId={reviewId} findingIndex={repair.finding_index} onDone={(text) => setNote({ ok: true, text })} />
              <span className={styles.note}>Your file changed after this fix was written. A new fix is written against the current code.</span>
            </div>
          )}
        </div>
      )}
    </article>
  );
}

/* ─── Regenerate one fix against the current code ─── */

async function requestRepair(reviewId: string, findingIndex: number): Promise<string> {
  try {
    const res = await fetch(`${getOrchestratorUrl()}/api/repair`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ review_id: reviewId, finding_index: findingIndex }),
    });
    const data = await res.json();
    return data.message || (data.success ? "Writing a new fix" : "Could not start the repair");
  } catch (err) {
    return `Could not reach the orchestrator: ${err}`;
  }
}

function RegenerateButton({ reviewId, findingIndex, onDone }: { reviewId: string; findingIndex: number; onDone: (text: string) => void }) {
  const [busy, setBusy] = useState(false);
  return (
    <button
      type="button"
      className={ui.btn}
      disabled={busy}
      onClick={async () => {
        setBusy(true);
        onDone(await requestRepair(reviewId, findingIndex));
      }}
    >
      <RefreshCw size={16} aria-hidden /> {busy ? "Regenerating…" : "Regenerate against current code"}
    </button>
  );
}

/* ─── Apply every verified fix in one step ─── */

interface Outcome {
  finding_index: number;
  finding_indices: number[];
  title: string;
  file: string;
  status: "fits" | "already_applied" | "conflict" | "skipped";
  message: string;
}

interface BatchResponse {
  success: boolean;
  dry_run: boolean;
  message: string;
  outcomes: Outcome[];
  files_changed: string[];
}

const OUTCOME: Record<Outcome["status"], { label: string; className: string }> = {
  fits: { label: "Fits", className: ui.pillOk },
  already_applied: { label: "Already applied", className: ui.pill },
  conflict: { label: "Out of date", className: ui.pillCrit },
  skipped: { label: "Not verified", className: ui.pillWarn },
};

function ApplyAllPanel({ reviewId, repairs, repairsRunning }: { reviewId: string; repairs: RepairResult[]; repairsRunning: Set<number> }) {
  const [check, setCheck] = useState<BatchResponse | null>(null);
  const [done, setDone] = useState<BatchResponse | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [regenerating, setRegenerating] = useState<Record<number, string>>({});

  const verified = repairs.filter((r) => r.status === "succeeded" && r.patch?.trim()).length;
  // a repair finished or was replaced since the check: the check is out of date
  const signature = repairs.map((r) => `${r.finding_index}:${r.status}:${r.patch?.length ?? 0}`).join("|");
  const [checkedFor, setCheckedFor] = useState("");
  const checkIsCurrent = check !== null && checkedFor === signature;

  if (verified === 0) return null;

  const call = async (dryRun: boolean, only?: number[]): Promise<BatchResponse | null> => {
    setBusy(true);
    setError(null);
    try {
      const res = await fetch(`${getOrchestratorUrl()}/api/fix/apply-all`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ review_id: reviewId, dry_run: dryRun, only: only ?? null }),
      });
      const data = (await res.json()) as Partial<BatchResponse>;
      if (!res.ok || typeof data.success !== "boolean") {
        setError(data.message || "The orchestrator could not check the fixes. Is it up to date?");
        return null;
      }
      return { dry_run: dryRun, message: "", files_changed: [], ...data, outcomes: data.outcomes ?? [] } as BatchResponse;
    } catch (err) {
      setError(`Could not reach the orchestrator: ${err}`);
      return null;
    } finally {
      setBusy(false);
    }
  };

  const runCheck = async () => {
    setDone(null);
    const data = await call(true);
    if (data) {
      setCheck(data);
      setCheckedFor(signature);
    }
  };

  const apply = async (only?: number[]) => {
    const data = await call(false, only);
    if (data) {
      setDone(data);
      if (data.success) setCheck(null);
    }
  };

  const outcomes = checkIsCurrent ? check.outcomes : [];
  const fits = outcomes.filter((o) => o.status === "fits");
  const conflicts = outcomes.filter((o) => o.status === "conflict");

  return (
    <section aria-label="Apply all fixes" className={`${ui.card} ${styles.applyAll}`}>
      <div className={styles.applyHead}>
        <div style={{ flex: 1, minWidth: 220 }}>
          <h2 className={ui.cardTitle}>Apply all verified fixes</h2>
          <p className={styles.note}>
            {verified} verified fix{verified === 1 ? "" : "es"}. They are checked together first: either all of them land in your files or nothing changes.
          </p>
        </div>
        {!checkIsCurrent ? (
          <button type="button" className={ui.btnPrimary} onClick={runCheck} disabled={busy}>
            <CheckCheck size={16} aria-hidden /> {busy ? "Checking…" : "Check fixes"}
          </button>
        ) : conflicts.length === 0 && fits.length > 0 ? (
          <button type="button" className={ui.btnPrimary} onClick={() => apply()} disabled={busy}>
            <FolderOpen size={16} aria-hidden /> {busy ? "Applying…" : `Apply ${fits.length} fix${fits.length === 1 ? "" : "es"}`}
          </button>
        ) : (
          <button type="button" className={ui.btn} onClick={runCheck} disabled={busy}>
            <CheckCheck size={16} aria-hidden /> Check again
          </button>
        )}
      </div>

      {checkIsCurrent && (
        <>
          <p className={styles.note} role="status" style={{ color: conflicts.length ? "var(--warn)" : "var(--ok)" }}>
            {check.message}
          </p>
          <ul className={styles.outcomes}>
            {outcomes.map((o) => (
              <li key={o.finding_index}>
                <span className={OUTCOME[o.status].className}>{OUTCOME[o.status].label}</span>
                <span className={styles.outcomeTitle}>{o.title}</span>
                <span className={styles.itemMeta}>{o.file}</span>
                {o.status === "conflict" &&
                  (o.finding_indices.some((i) => repairsRunning.has(i)) ? (
                    <span className={styles.note}>Regenerating…</span>
                  ) : regenerating[o.finding_index] ? (
                    <span className={styles.note}>{regenerating[o.finding_index]}</span>
                  ) : (
                    <button
                      type="button"
                      className={`${ui.btn} ${ui.btnSmall}`}
                      onClick={async () => {
                        const msg = await requestRepair(reviewId, o.finding_index);
                        setRegenerating((m) => ({ ...m, [o.finding_index]: msg }));
                      }}
                    >
                      <RefreshCw size={14} aria-hidden /> Regenerate
                    </button>
                  ))}
              </li>
            ))}
          </ul>
          {conflicts.length > 0 && fits.length > 0 && (
            <div className={styles.actions}>
              <button type="button" className={ui.btn} onClick={() => apply(fits.map((o) => o.finding_index))} disabled={busy}>
                <FolderOpen size={16} aria-hidden /> Apply the {fits.length} that fit
              </button>
              <span className={styles.note}>The out-of-date ones can be regenerated and applied after.</span>
            </div>
          )}
        </>
      )}

      {done && (
        <p role="status" className={styles.note} style={{ color: done.success ? "var(--ok)" : "var(--crit)" }}>
          {done.message}
          {done.success && done.files_changed.length > 0 && ` (${done.files_changed.join(", ")})`}
        </p>
      )}
      {error && <p className={styles.error}>{error}</p>}
    </section>
  );
}
