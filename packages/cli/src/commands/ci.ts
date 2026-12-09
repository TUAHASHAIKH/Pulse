/**
 * Pulse CLI — CI / machine-readable review
 *
 *   pulse review --ci                       review, print a plain summary, exit code
 *   pulse review --ci --base origin/main    review <base>...HEAD (typical CI job)
 *   pulse review --fail-on warning          fail on warnings too (default: critical)
 *   pulse review --sarif pulse.sarif        write SARIF 2.1.0 (GitHub code scanning)
 *   pulse review --json pulse.json          write the raw review result
 *
 * Exit codes:
 *   0  no findings at or above --fail-on
 *   1  findings at or above --fail-on
 *   2  the review could not run, or an agent failed (never a silent pass)
 *
 * If no orchestrator is running, one is started for this review (no dashboard)
 * and stopped afterwards. Output files are written separately from stdout so
 * orchestrator logs can't corrupt them.
 */

import { exec } from "node:child_process";
import { createHash } from "node:crypto";
import { writeFile } from "node:fs/promises";
import { join } from "node:path";
import { promisify } from "node:util";
import treeKill from "tree-kill";
import type { ChildProcess } from "node:child_process";
import { ensureVenv, installDeps } from "../utils/python.js";
import { spawnOrchestrator, waitForHealthy } from "../utils/process.js";
import { getCliVersion } from "../utils/version.js";
import { resolvePaths } from "./review.js";

const execAsync = promisify(exec);
const MAX_BUFFER = 1024 * 1024 * 20;

type Severity = "critical" | "warning" | "info";
const RANK: Record<Severity, number> = { critical: 3, warning: 2, info: 1 };

interface CiFinding {
  file: string;
  line: number;
  severity: Severity;
  category: string;
  title: string;
  explanation: string;
  suggested_fix?: string;
  confidence?: number;
  evidence?: string;
  source?: string;
  rule_id?: string | null;
}

interface CiResult {
  status: string;
  review_id?: string;
  message?: string;
  results?: Array<{ agent_name: string; error?: string | null; findings: CiFinding[] }>;
}

export interface CiOptions {
  pr?: string;
  port?: number;
  base?: string;
  failOn?: string;
  sarif?: string;
  json?: string;
}

// ─── Entry ───

export async function ciReviewCommand(options: CiOptions): Promise<void> {
  const failOn = (options.failOn || "critical").toLowerCase();
  if (!["critical", "warning", "info", "none"].includes(failOn)) {
    console.error(`--fail-on must be critical, warning, info or none (got "${failOn}")`);
    process.exit(2);
  }
  const port = options.port || 8000;
  const baseUrl = `http://localhost:${port}`;
  process.env.LOG_LEVEL ||= "WARNING"; // keep a spawned orchestrator quiet

  let started: ChildProcess | null = null;
  let exitCode = 2;
  try {
    const projectRoot = await gitRoot();
    if (!(await isHealthy(baseUrl))) {
      log(`No orchestrator on :${port} — starting one for this review...`);
      started = await startOrchestrator(projectRoot, port);
    }

    const body = await buildRequest(options, projectRoot);
    if (!body) {
      log("No changes to review.");
      exitCode = 0;
      return;
    }

    const res = await fetch(`${baseUrl}/api/review`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    const data = (await res.json()) as CiResult;

    if (options.json) {
      await writeFile(options.json, JSON.stringify(data, null, 2), "utf-8");
      log(`JSON written to ${options.json}`);
    }
    if (data.status === "error") {
      log(`Review failed: ${data.message}`);
      return;
    }

    const results = data.results || [];
    const findings = results.flatMap((r) => r.findings.map((f) => ({ ...f, agent: r.agent_name })));
    if (options.sarif) {
      await writeFile(options.sarif, JSON.stringify(toSarif(findings), null, 2), "utf-8");
      log(`SARIF written to ${options.sarif}`);
    }

    printSummary(findings);

    const agentErrors = results.filter((r) => r.error);
    for (const r of agentErrors) log(`ERROR: ${r.agent_name} agent did not complete: ${r.error}`);

    const blocking = failOn === "none"
      ? []
      : findings.filter((f) => (RANK[f.severity] || 0) >= RANK[failOn as Severity]);

    if (agentErrors.length) {
      log("Result: review incomplete (agent errors) — exit 2");
      exitCode = 2;
    } else if (blocking.length) {
      log(`Result: ${blocking.length} finding(s) at or above "${failOn}" — exit 1`);
      exitCode = 1;
    } else {
      log(`Result: no findings at or above "${failOn}" — exit 0`);
      exitCode = 0;
    }
  } catch (err) {
    log(`Review could not run: ${err instanceof Error ? err.message : String(err)}`);
    exitCode = 2;
  } finally {
    if (started?.pid) await new Promise<void>((done) => treeKill(started!.pid!, () => done()));
    process.exit(exitCode);
  }
}

// ─── Review input ───

async function buildRequest(options: CiOptions, projectRoot: string): Promise<Record<string, unknown> | null> {
  if (options.pr) {
    const m = options.pr.match(/^([\w.-]+\/[\w.-]+)#(\d+)$/);
    if (!m) throw new Error(`--pr must look like owner/repo#123 (got "${options.pr}")`);
    return { repo: m[1], pr_number: parseInt(m[2], 10), project_root: projectRoot };
  }
  const diff = await localDiff(options.base);
  return diff.trim() ? { diff, project_root: projectRoot } : null;
}

async function localDiff(base?: string): Promise<string> {
  const run = async (cmd: string) => (await execAsync(cmd, { maxBuffer: MAX_BUFFER })).stdout;
  if (base) return run(`git diff ${quote(base)}...HEAD`);
  const staged = await run("git diff --cached");
  if (staged.trim()) return staged;
  const unstaged = await run("git diff HEAD");
  if (unstaged.trim()) return unstaged;
  try {
    return await run("git diff HEAD~1 HEAD"); // clean tree (CI): review the last commit
  } catch {
    return "";
  }
}

function quote(ref: string): string {
  if (!/^[\w./~^@{}-]+$/.test(ref)) throw new Error(`Invalid git ref: ${ref}`);
  return ref;
}

async function gitRoot(): Promise<string> {
  try {
    return (await execAsync("git rev-parse --show-toplevel")).stdout.trim();
  } catch {
    throw new Error("Not inside a git repository");
  }
}

// ─── Orchestrator ───

async function isHealthy(baseUrl: string): Promise<boolean> {
  try {
    return (await fetch(`${baseUrl}/health`)).ok;
  } catch {
    return false;
  }
}

async function startOrchestrator(projectRoot: string, port: number): Promise<ChildProcess> {
  const paths = resolvePaths();
  const venvPath = await ensureVenv(projectRoot);
  await installDeps(venvPath, join(paths.orchestratorDir, "requirements.txt"));
  const child = spawnOrchestrator({
    orchestratorPort: port,
    dashboardPort: 0,
    venvPath,
    orchestratorDir: paths.orchestratorDir,
    dashboardDir: "",
  });
  child.on("error", () => {});
  if (!(await waitForHealthy(`http://localhost:${port}/health`, 60_000))) {
    if (child.pid) treeKill(child.pid);
    throw new Error("Orchestrator failed to start (health check timed out)");
  }
  return child;
}

// ─── Output ───

function log(msg: string): void {
  process.stderr.write(`[pulse] ${msg}\n`);
}

function printSummary(findings: Array<CiFinding & { agent: string }>): void {
  const order = [...findings].sort((a, b) => (RANK[b.severity] || 0) - (RANK[a.severity] || 0));
  const counts = { critical: 0, warning: 0, info: 0 };
  for (const f of findings) counts[f.severity] = (counts[f.severity] || 0) + 1;
  log(`${findings.length} finding(s): ${counts.critical} critical, ${counts.warning} warning, ${counts.info} info`);
  for (const f of order) {
    log(`  ${f.severity.toUpperCase().padEnd(8)} ${f.file}:${f.line}  [${f.agent}/${f.category}] ${f.title}`);
  }
}

const SECURITY_SEVERITY: Record<Severity, string> = { critical: "9.0", warning: "6.0", info: "3.0" };

export function fingerprint(category: string, file: string, evidence: string): string {
  // Same recipe as app/validation/suppression.py so IDs match the dashboard's
  const code = (evidence || "")
    .split("\n")
    .map((l) => l.replace(/^\++/, "").trim())
    .filter(Boolean)
    .map((l) => l.split(/\s+/).join(" "))
    .join(" ");
  const path = (file || "").replace(/\\/g, "/").replace(/^[./]+/, "");
  const raw = [(category || "").toLowerCase().trim(), path, code].join("|");
  return createHash("sha256").update(raw, "utf8").digest("hex").slice(0, 16);
}

export function toSarif(findings: Array<CiFinding & { agent: string }>): Record<string, unknown> {
  const rules = new Map<string, Record<string, unknown>>();
  const results = findings.map((f) => {
    const ruleId = `${f.agent}/${f.category}`;
    if (!rules.has(ruleId)) {
      rules.set(ruleId, {
        id: ruleId,
        name: f.category,
        shortDescription: { text: `${f.agent}: ${f.category}` },
        properties: {
          tags: [f.agent, ...(f.agent === "security" ? ["security"] : [])],
          ...(f.agent === "security" ? { "security-severity": SECURITY_SEVERITY[f.severity] } : {}),
        },
      });
    }
    const text = [f.title, f.explanation, f.suggested_fix ? `Suggested fix:\n${f.suggested_fix}` : ""]
      .filter(Boolean)
      .join("\n\n");
    return {
      ruleId,
      level: f.severity === "critical" ? "error" : f.severity === "warning" ? "warning" : "note",
      message: { text },
      locations: [{
        physicalLocation: {
          artifactLocation: { uri: f.file.replace(/\\/g, "/"), uriBaseId: "%SRCROOT%" },
          region: { startLine: Math.max(1, f.line || 1) },
        },
      }],
      partialFingerprints: { "pulseFindingHash/v1": fingerprint(f.category, f.file, f.evidence || "") },
      properties: {
        confidence: f.confidence,
        source: f.source || "llm",
        ...(f.rule_id ? { toolRule: f.rule_id } : {}),
      },
    };
  });

  return {
    $schema: "https://json.schemastore.org/sarif-2.1.0.json",
    version: "2.1.0",
    runs: [{
      tool: {
        driver: {
          name: "Pulse",
          version: getCliVersion(),
          informationUri: "https://www.npmjs.com/package/pulse-agent",
          rules: [...rules.values()],
        },
      },
      results,
    }],
  };
}

