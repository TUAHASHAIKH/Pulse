"use client";

import { useState, type ReactNode } from "react";
import { Check, Copy, Siren } from "lucide-react";
import { EmptyState, PageHeader } from "../ui/PageHeader";
import { Patch } from "../ui/Patch";
import { duration, timeAgo } from "../../lib/format";
import { useIncident, useIncidents, type FixStatus, type Incident, type IncidentSummary } from "../../lib/incidents";
import ui from "../ui/ui.module.css";
import list from "./Repairs.module.css";
import styles from "./Incidents.module.css";

interface Badge {
  label: string;
  className: string;
}

function appBadge(i: IncidentSummary): Badge {
  switch (i.status) {
    case "recovered":
      return { label: "Recovered", className: ui.pillOk };
    case "healing":
      return { label: "Healing", className: ui.pillAccent };
    case "needs_person":
      return { label: "Needs a person", className: ui.pillCrit };
    default:
      return i.watch_only ? { label: "Reported only", className: ui.pillWarn } : { label: "Open", className: ui.pillCrit };
  }
}

function fixBadge(fix: { status: FixStatus; proven: boolean }): Badge {
  if (fix.status === "succeeded") {
    return fix.proven ? { label: "Fix verified", className: ui.pillOk } : { label: "Fix not proven", className: ui.pillWarn };
  }
  if (fix.status === "unverified") return { label: "Fix not verified", className: ui.pillWarn };
  return { label: "No fix found", className: ui.pillCrit };
}

const time = (seconds: number) => new Date(seconds * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" });

export function IncidentsView() {
  const { incidents, error } = useIncidents();
  const [selected, setSelected] = useState<string | null>(null);
  // Nothing chosen: follow the newest incident
  const id = incidents?.find((i) => i.id === selected)?.id ?? incidents?.[0]?.id ?? null;
  const { incident, error: detailError } = useIncident(id);

  return (
    <div className={ui.page}>
      <PageHeader title="Incidents" meta={<span>Problems in your live apps: what broke, what Guard did about it, and the code fix.</span>} />

      {incidents && error && (
        <p role="status" className={list.error}>
          Can&apos;t refresh: {error}. This is the last known state.
        </p>
      )}

      {!incidents ? (
        <div className={ui.card}>
          <EmptyState icon={<Siren size={24} aria-hidden />} title={error ? "Can't load incidents" : "Loading incidents"}>
            {error && `${error}. Start Pulse with "pulse start" and keep it running.`}
          </EmptyState>
        </div>
      ) : incidents.length === 0 ? (
        <div className={ui.card}>
          <EmptyState icon={<Siren size={24} aria-hidden />} title="No incidents yet">
            Run Guard next to a live app. When the app breaks, the incident appears here.
            <Command text="pulse guard my-container" />
          </EmptyState>
        </div>
      ) : (
        <div className={list.layout}>
          <section aria-label="Incident list" className={`${ui.card} ${list.list}`}>
            {incidents.map((i) => {
              const state = appBadge(i);
              const fix = i.fix && fixBadge(i.fix);
              return (
                <button key={i.id} type="button" className={i.id === id ? list.itemActive : list.item} aria-pressed={i.id === id} onClick={() => setSelected(i.id)}>
                  <span className={styles.itemTitle}>{i.title}</span>
                  <span className={list.itemMeta}>
                    {i.app} · {timeAgo(i.detected_at * 1000)}
                  </span>
                  <span className={styles.badges}>
                    <span className={state.className}>{state.label}</span>
                    {fix && <span className={fix.className}>{fix.label}</span>}
                  </span>
                </button>
              );
            })}
          </section>
          {incident ? (
            <IncidentDetail key={incident.id} incident={incident} />
          ) : (
            <div className={`${ui.card} ${list.detail}`}>
              <p className={detailError ? list.error : list.note}>{detailError ?? "Loading…"}</p>
            </div>
          )}
        </div>
      )}
    </div>
  );
}

function IncidentDetail({ incident }: { incident: Incident }) {
  const state = appBadge(incident);
  const { error, release, repair } = incident;
  const lastGood = incident.actions.filter((a) => a.worked).at(-1);
  // Guard waits 2 quiet minutes before it says "recovered"; the app itself is back when the action is done
  const backAfter = incident.status === "recovered" && lastGood ? lastGood.at + lastGood.seconds - incident.started_at : null;

  return (
    <article aria-label="Incident detail" className={`${ui.card} ${list.detail}`}>
      <div className={list.detailHead}>
        <h2 className={list.detailTitle}>{incident.title}</h2>
        <span className={state.className}>{state.label}</span>
      </div>

      <dl className={list.facts}>
        <Fact label="App" value={incident.app} />
        <Fact label="Broken release" value={release.commit ? release.commit.slice(0, 7) : release.image || release.image_id.slice(7, 19)} />
        <Fact label="Noticed after" value={duration(Math.max(0, incident.detected_at - incident.started_at))} />
        <Fact label="Working again after" value={backAfter !== null ? duration(Math.max(0, backAfter)) : "—"} />
      </dl>

      <Step title="What broke">
        {error?.file ? (
          <p className={list.prose}>
            The app failed in <code className={ui.mono}>{error.file}</code>, line {error.line}.
          </p>
        ) : (
          <p className={list.prose}>{error ? "The log shows an error, but not which line of code." : "The app left no error in its log."}</p>
        )}
        {(error?.stack || incident.logs) && (
          <details className={list.details}>
            <summary>App log</summary>
            <div className={list.testOutput}>{incident.logs || error?.stack}</div>
          </details>
        )}
      </Step>

      <Step title="What Guard did">
        {incident.watch_only && <p className={list.prose}>Guard only reported this. It restarts or rolls back an app when you start it with --act.</p>}
        <ol className={styles.timeline}>
          {incident.timeline.map((t, i) => (
            <li key={i}>
              <time dateTime={new Date(t.at * 1000).toISOString()}>{time(t.at)}</time>
              <span>{t.text}</span>
            </li>
          ))}
        </ol>
      </Step>

      <Step title="The code fix" badge={repair ? fixBadge({ status: repair.status, proven: repair.crash_reproduced }) : undefined}>
        {repair ? <Fix repair={repair} /> : <NoFix incident={incident} />}
        {/^https:\/\//.test(incident.issue_url ?? "") && (
          <p className={list.note}>
            {!repair && !incident.no_fix_reason && "GitHub may already be working on a fix. "}
            <a href={incident.issue_url} target="_blank" rel="noreferrer">
              Open the GitHub issue
            </a>
          </p>
        )}
      </Step>
    </article>
  );
}

function Fix({ repair }: { repair: NonNullable<Incident["repair"]> }) {
  const hasFix = repair.status === "succeeded" || repair.status === "unverified";
  const proof = !hasFix
    ? `No working fix after ${repair.attempts} attempt${repair.attempts === 1 ? "" : "s"}.`
    : repair.status === "unverified"
      ? "The fix fits the code, but no test could confirm it. Check it yourself before you merge it."
      : !repair.crash_reproduced
        ? "All tests pass with the fix, but none of them shows this crash. Check it yourself before you merge it."
        : repair.crash_test
          ? "Pulse wrote a test that failed with this crash. It passes with the fix, and no other test broke."
          : "The app's own tests failed with this crash. They pass with the fix.";
  return (
    <>
      <p className={list.prose}>{proof}</p>
      {hasFix && repair.explanation && <p className={list.prose}>{repair.explanation}</p>}
      {hasFix && repair.patch.trim() && <Patch text={repair.patch.trim()} file={repair.file} />}
      {repair.crash_test && <Patch text={repair.crash_test_code} file={`${repair.crash_test} (new test)`} plain />}
      {repair.test_output && (
        <details className={list.details} open={!hasFix}>
          <summary>Test output</summary>
          <div className={list.testOutput}>{repair.test_output}</div>
        </details>
      )}
      {repair.branch && (
        <div className={styles.next}>
          <p className={list.note}>The fix is on a branch on this computer. Nothing was pushed or merged: that is your decision.{!repair.folder && " Run this in the app's repository:"}</p>
          <Command text={`git ${repair.folder ? `-C "${repair.folder}" ` : ""}show ${repair.branch}`} />
        </div>
      )}
    </>
  );
}

function NoFix({ incident }: { incident: Incident }) {
  if (incident.no_fix_reason) return <p className={list.prose}>{incident.no_fix_reason}</p>;
  return (
    <div className={styles.next}>
      <p className={list.prose}>The bug is still in the code. Pulse can write a fix and test it. This uses your AI key.</p>
      <Command text={`pulse heal ${incident.id}`} />
      <p className={list.note}>If the app&apos;s code is in another folder, add --code and that folder.</p>
      {!incident.release.commit && (
        <p className={list.note}>This release did not record its commit, so Pulse would repair your latest commit. Check that it still has this bug.</p>
      )}
    </div>
  );
}

function Step({ title, badge, children }: { title: string; badge?: Badge; children: ReactNode }) {
  return (
    <section className={styles.step}>
      <h3 className={styles.stepTitle}>
        {title}
        {badge && <span className={badge.className}>{badge.label}</span>}
      </h3>
      {children}
    </section>
  );
}

function Fact({ label, value }: { label: string; value: string }) {
  return (
    <div className={list.fact}>
      <dt className={list.factLabel}>{label}</dt>
      <dd className={list.factValue}>{value}</dd>
    </div>
  );
}

function Command({ text }: { text: string }) {
  const [copied, setCopied] = useState(false);
  return (
    <div className={styles.command}>
      <code>{text}</code>
      <button
        type="button"
        aria-label={copied ? "Copied" : "Copy command"}
        onClick={async () => {
          try {
            await navigator.clipboard.writeText(text);
            setCopied(true);
            setTimeout(() => setCopied(false), 1500);
          } catch {
            /* no permission: the text can still be selected */
          }
        }}
      >
        {copied ? <Check size={16} aria-hidden /> : <Copy size={16} aria-hidden />}
      </button>
    </div>
  );
}
