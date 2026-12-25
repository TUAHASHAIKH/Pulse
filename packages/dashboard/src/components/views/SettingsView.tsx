"use client";

import { useEffect, useMemo, useState, type ReactNode } from "react";
import { Settings as SettingsIcon } from "lucide-react";
import { EmptyState, PageHeader } from "../ui/PageHeader";
import { send } from "../../lib/api";
import { getOrchestratorUrl } from "../../lib/config";
import { usePushHook } from "../../lib/hook";
import ui from "../ui/ui.module.css";
import styles from "./Settings.module.css";

interface Settings {
  auto_review_push: boolean;
  block_push: boolean;
  min_confidence_threshold: number;
  max_findings_per_file: number;
  max_findings_per_agent: number;
  strict_evidence_validation: boolean;
  agent_timeout_seconds: number;
  static_analysis: boolean;
  redact_secrets: boolean;
  llm_cache: boolean;
  llm_cache_days: number;
  auto_repair: boolean;
  repair_max_attempts: number;
  repair_min_confidence: number;
  repair_concurrency: number;
  fix_delivery: "ask" | "local" | "pr_comment" | "branch";
}

/** Same defaults as the orchestrator's settings_store.py */
const DEFAULTS: Settings = {
  auto_review_push: false,
  block_push: true,
  min_confidence_threshold: 0.6,
  max_findings_per_file: 8,
  max_findings_per_agent: 15,
  strict_evidence_validation: true,
  agent_timeout_seconds: 120,
  static_analysis: true,
  redact_secrets: true,
  llm_cache: true,
  llm_cache_days: 7,
  auto_repair: true,
  repair_max_attempts: 3,
  repair_min_confidence: 0.6,
  repair_concurrency: 2,
  fix_delivery: "ask",
};

const SECTIONS = [
  { id: "push", label: "Git push" },
  { id: "quality", label: "Review quality" },
  { id: "privacy", label: "Analysis & privacy" },
  { id: "repair", label: "Repairs" },
  { id: "delivery", label: "Fix delivery" },
];

const DELIVERY: { id: Settings["fix_delivery"]; label: string; hint: string }[] = [
  { id: "ask", label: "Ask every time", hint: "Choose apply, branch or PR comment on the Repairs page" },
  { id: "local", label: "Apply locally", hint: "Patch your working tree with git apply (no commit)" },
  { id: "pr_comment", label: "Post as PR comment", hint: "Suggest the fix on the pull request" },
  { id: "branch", label: "Commit to a new branch", hint: "Create a pulse/fix-* branch with the fix" },
];

export function SettingsView({ isConnected }: { isConnected: boolean }) {
  const hookMissing = usePushHook(isConnected) === false;
  const [saved, setSaved] = useState<Settings | null>(null);
  const [draft, setDraft] = useState<Settings | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [status, setStatus] = useState<{ ok: boolean; text: string } | null>(null);
  const [saving, setSaving] = useState(false);

  useEffect(() => {
    if (!isConnected) return;
    fetch(`${getOrchestratorUrl()}/api/settings`)
      .then((r) => r.json())
      .then((data) => {
        const merged = { ...DEFAULTS, ...data } as Settings;
        setSaved(merged);
        setDraft(merged);
        setError(null);
      })
      .catch((e) => setError(String(e)));
  }, [isConnected]);

  const changed = useMemo(() => {
    if (!saved || !draft) return [] as (keyof Settings)[];
    return (Object.keys(draft) as (keyof Settings)[]).filter((k) => draft[k] !== saved[k]);
  }, [saved, draft]);

  const set = <K extends keyof Settings>(key: K, value: Settings[K]) => {
    setDraft((d) => (d ? { ...d, [key]: value } : d));
    setStatus(null);
  };

  const save = async () => {
    if (!draft) return;
    setSaving(true);
    const { ok, message } = await send("POST", "/api/settings", draft);
    if (ok) setSaved(draft);
    setStatus({ ok, text: ok ? "Settings saved" : `Not saved. ${message}` });
    setSaving(false);
  };

  if (!draft) {
    return (
      <div className={ui.page}>
        <PageHeader title="Settings" />
        <div className={ui.card}>
          <EmptyState icon={<SettingsIcon size={24} aria-hidden />} title={isConnected ? (error ? "Could not load settings" : "Loading settings…") : "Orchestrator offline"}>
            {isConnected ? error : "Start Pulse with `pulse start` to change settings."}
          </EmptyState>
        </div>
      </div>
    );
  }

  return (
    <div className={ui.page}>
      <div className={styles.layout}>
        <aside className={styles.toc} aria-label="Settings sections">
          <h1 className={ui.title} style={{ marginBottom: 14 }}>Settings</h1>
          {SECTIONS.map((s) => (
            <a key={s.id} href={`#${s.id}`} className={styles.tocLink}>
              {s.label}
            </a>
          ))}
        </aside>

        <div className={styles.sections}>
          <Section id="push" title="Git push" desc="Review your changes automatically before every push">
            <Toggle label="Review before push" hint={hookMissing ? "The hook is not there yet: run `pulse hooks install` once in this project" : "Runs Pulse from a pre-push hook in this repository"} checked={draft.auto_review_push} onChange={(v) => set("auto_review_push", v)} />
            <Toggle label="Ask before pushing when issues are found" hint="When off, the push always continues and findings are only shown" checked={draft.block_push} onChange={(v) => set("block_push", v)} />
          </Section>

          <Section id="quality" title="Review quality" desc="Trade recall for less noise">
            <Row label="Minimum confidence" hint="Findings below this are dropped" htmlFor="min_conf">
              <input id="min_conf" className={styles.range} type="range" min={0} max={1} step={0.05} value={draft.min_confidence_threshold} onChange={(e) => set("min_confidence_threshold", parseFloat(e.target.value))} />
              <span className={styles.rangeValue}>{draft.min_confidence_threshold.toFixed(2)}</span>
            </Row>
            <NumberRow id="per_file" label="Max findings per file" hint="Warnings and info per file; critical findings are always shown" min={1} max={20} value={draft.max_findings_per_file} onChange={(v) => set("max_findings_per_file", v)} />
            <NumberRow id="per_agent" label="Max findings per agent" min={1} max={25} value={draft.max_findings_per_agent} onChange={(v) => set("max_findings_per_agent", v)} />
            <NumberRow id="timeout" label="Agent timeout" hint="A slow agent reports an error instead of hanging the push" min={10} max={900} unit="seconds" value={draft.agent_timeout_seconds} onChange={(v) => set("agent_timeout_seconds", v)} />
            <Toggle label="Strict evidence check" hint="Drop findings whose quoted code isn't in the diff" checked={draft.strict_evidence_validation} onChange={(v) => set("strict_evidence_validation", v)} />
          </Section>

          <Section id="privacy" title="Analysis & privacy" desc="What runs locally and what reaches the LLM provider">
            <Toggle label="Static analysis" hint="ruff, bandit, secrets and syntax checks run first and guide the agents" checked={draft.static_analysis} onChange={(v) => set("static_analysis", v)} />
            <Toggle label="Redact secrets before sending" hint="Keys and passwords are replaced before code leaves your machine" checked={draft.redact_secrets} onChange={(v) => set("redact_secrets", v)} />
            <Toggle label="Reuse replies for unchanged code" hint="Caches LLM replies in .pulse/cache so re-reviews are instant" checked={draft.llm_cache} onChange={(v) => set("llm_cache", v)} />
            {draft.llm_cache && (
              <NumberRow id="cache_days" label="Keep cached replies for" min={1} max={90} unit="days" value={draft.llm_cache_days} onChange={(v) => set("llm_cache_days", v)} />
            )}
            <CacheRow />
          </Section>

          <Section id="repair" title="Repairs" desc="Fixes are written by the repair agent and tested in a Docker sandbox">
            <Toggle label="Repair findings automatically" hint="Critical and warning findings above the confidence below" checked={draft.auto_repair} onChange={(v) => set("auto_repair", v)} />
            <Row label="Minimum confidence to repair" htmlFor="repair_conf">
              <input id="repair_conf" className={styles.range} type="range" min={0} max={1} step={0.05} value={draft.repair_min_confidence} onChange={(e) => set("repair_min_confidence", parseFloat(e.target.value))} />
              <span className={styles.rangeValue}>{draft.repair_min_confidence.toFixed(2)}</span>
            </Row>
            <NumberRow id="attempts" label="Attempts per fix" min={1} max={5} value={draft.repair_max_attempts} onChange={(v) => set("repair_max_attempts", v)} />
            <NumberRow id="concurrency" label="Repairs at the same time" hint="Each uses its own sandbox container" min={1} max={8} value={draft.repair_concurrency} onChange={(v) => set("repair_concurrency", v)} />
          </Section>

          <Section id="delivery" title="Fix delivery" desc="What happens to a verified fix">
            <fieldset style={{ border: 0 }}>
              <legend className={ui.muted} style={{ padding: "0 20px 10px", fontSize: 13 }}>Deliver verified fixes by</legend>
              <div className={styles.radios}>
                {DELIVERY.map((o) => (
                  <label key={o.id} className={styles.radio}>
                    <input type="radio" name="fix_delivery" value={o.id} checked={draft.fix_delivery === o.id} onChange={() => set("fix_delivery", o.id)} />
                    <span>
                      <span className={styles.settingLabel} style={{ display: "block" }}>{o.label}</span>
                      <span className={styles.settingHint}>{o.hint}</span>
                    </span>
                  </label>
                ))}
              </div>
            </fieldset>
          </Section>

          {(changed.length > 0 || status) && (
            <div className={styles.saveBar} role="status">
              <span className={styles.saveText} style={status ? { color: status.ok ? "var(--ok)" : "var(--crit)" } : undefined}>
                {status ? status.text : `${changed.length} unsaved change${changed.length === 1 ? "" : "s"}`}
              </span>
              {changed.length > 0 && (
                <>
                  <button type="button" className={ui.btn} onClick={() => setDraft(saved)} disabled={saving}>
                    Discard
                  </button>
                  <button type="button" className={ui.btnPrimary} onClick={save} disabled={saving}>
                    {saving ? "Saving…" : "Save changes"}
                  </button>
                </>
              )}
            </div>
          )}
        </div>
      </div>
    </div>
  );
}

/* ─── Pieces ─── */

function formatBytes(n: number): string {
  if (n < 1024) return `${n} B`;
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`;
  return `${(n / 1024 / 1024).toFixed(1)} MB`;
}

/** Size of .pulse/cache/llm with a button to empty it. */
function CacheRow() {
  const [stats, setStats] = useState<{ entries: number; bytes: number } | null>(null);
  const [busy, setBusy] = useState(false);
  const [note, setNote] = useState<string | null>(null);

  useEffect(() => {
    fetch(`${getOrchestratorUrl()}/api/cache`)
      .then((r) => r.json())
      .then(setStats)
      .catch(() => setStats(null));
  }, []);

  const clear = async () => {
    setBusy(true);
    const { ok, message, data } = await send<{ entries: number; bytes: number }>("DELETE", "/api/cache");
    if (ok && data) {
      setStats({ entries: 0, bytes: 0 });
      setNote(`Cleared ${data.entries} cached repl${data.entries === 1 ? "y" : "ies"} (${formatBytes(data.bytes)})`);
    } else {
      setNote(message);
    }
    setBusy(false);
  };

  return (
    <Row
      label="Cached replies"
      hint={
        note ??
        (stats
          ? `${stats.entries} repl${stats.entries === 1 ? "y" : "ies"} · ${formatBytes(stats.bytes)} in .pulse/cache/llm`
          : "Stored in .pulse/cache/llm")
      }
    >
      <button type="button" className={ui.btn} onClick={clear} disabled={busy || stats?.entries === 0}>
        {busy ? "Clearing…" : "Clear cache"}
      </button>
    </Row>
  );
}

function Section({ id, title, desc, children }: { id: string; title: string; desc?: string; children: ReactNode }) {
  return (
    <section id={id} className={styles.section} aria-labelledby={`${id}-title`}>
      <div className={styles.sectionHead}>
        <h2 id={`${id}-title`} className={styles.sectionTitle}>{title}</h2>
        {desc && <p className={styles.sectionDesc}>{desc}</p>}
      </div>
      {children}
    </section>
  );
}

function Row({ label, hint, htmlFor, children }: { label: string; hint?: string; htmlFor?: string; children: ReactNode }) {
  return (
    <div className={styles.setting}>
      <div className={styles.settingText}>
        <label htmlFor={htmlFor} className={styles.settingLabel}>{label}</label>
        {hint && <div className={styles.settingHint}>{hint}</div>}
      </div>
      {children}
    </div>
  );
}

function Toggle({ label, hint, checked, onChange }: { label: string; hint?: string; checked: boolean; onChange: (v: boolean) => void }) {
  return (
    <div className={styles.setting}>
      <div className={styles.settingText}>
        <div className={styles.settingLabel}>{label}</div>
        {hint && <div className={styles.settingHint}>{hint}</div>}
      </div>
      <button type="button" role="switch" aria-checked={checked} aria-label={label} className={styles.switch} onClick={() => onChange(!checked)}>
        <span className={styles.knob} />
      </button>
    </div>
  );
}

function NumberRow({
  id, label, hint, min, max, unit, value, onChange,
}: { id: string; label: string; hint?: string; min: number; max: number; unit?: string; value: number; onChange: (v: number) => void }) {
  const [typed, setTyped] = useState<string | null>(null); // "1" is no mistake on the way to "120"
  return (
    <Row label={label} hint={hint} htmlFor={id}>
      <input
        id={id}
        className={styles.number}
        type="number"
        min={min}
        max={max}
        value={typed ?? value}
        onChange={(e) => {
          setTyped(e.target.value);
          const n = Number(e.target.value);
          if (Number.isInteger(n) && n >= min && n <= max) onChange(n);
        }}
        onBlur={() => {
          const n = parseInt(typed ?? "", 10);
          if (!Number.isNaN(n)) onChange(Math.min(max, Math.max(min, n)));
          setTyped(null);
        }}
      />
      {unit && <span className={styles.unit}>{unit}</span>}
    </Row>
  );
}
