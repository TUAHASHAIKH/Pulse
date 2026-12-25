/**
 * Pulse CLI — Child Process Management
 *
 * Manages the orchestrator (uvicorn) and dashboard (Next.js standalone)
 * as child processes. Handles spawning, PID tracking, health polling,
 * and graceful shutdown.
 */

import { execFile, spawn, type ChildProcess, type SpawnOptions as NodeSpawnOptions } from "node:child_process";
import { readFile, writeFile, unlink, mkdir } from "node:fs/promises";
import { existsSync, mkdirSync, openSync } from "node:fs";
import { join, dirname } from "node:path";
import { promisify } from "node:util";
import treeKill from "tree-kill";
import { apiUrl } from "./api.js";
import { getVenvPython } from "./python.js";
import { prefixStream } from "./ui.js";
import chalk from "chalk";

const run = promisify(execFile);

// ─── Types ───

export interface PidInfo {
  orchestratorPid: number;
  dashboardPid?: number;
  startedAt: string;
}

// Pulse has no login, so only this computer may connect to it. 0.0.0.0 would let
// anyone on the same network read reviews and use the owner's API key.
const HOST = "127.0.0.1";

export interface SpawnOptions {
  projectRoot: string;
  orchestratorPort: number;
  dashboardPort: number;
  venvPath: string;
  orchestratorDir: string;
  dashboardDir: string;
  /** Goes on when this command has ended, and writes to a log file instead of the terminal. */
  background?: boolean;
}

export const logPath = (projectRoot: string) => join(projectRoot, ".pulse", "pulse.log");

/**
 * Windows ends a normal child together with its parent, and a pipe to the
 * terminal breaks then: in the background it needs a group and a file of its own.
 */
function outputOf(opts: SpawnOptions, flags: "w" | "a"): NodeSpawnOptions {
  if (!opts.background) return { stdio: ["ignore", "pipe", "pipe"] };
  mkdirSync(join(opts.projectRoot, ".pulse"), { recursive: true });
  const log = openSync(logPath(opts.projectRoot), flags);
  return { stdio: ["ignore", log, log], detached: true, windowsHide: true };
}

// ─── Spawn Orchestrator ───

/**
 * Start the Python orchestrator via uvicorn from the venv.
 */
export function spawnOrchestrator(opts: SpawnOptions): ChildProcess {
  const child = spawn(
    getVenvPython(opts.venvPath),
    [
      "-m", "uvicorn", "app.main:app", // as a module: uvicorn.exe stops working when the project is moved
      "--host", HOST,
      "--port", String(opts.orchestratorPort),
    ],
    {
      cwd: opts.orchestratorDir,
      ...outputOf(opts, "w"),
      env: {
        ...process.env,
        PULSE_PROJECT_ROOT: opts.projectRoot,
        ...(opts.dashboardPort ? { DASHBOARD_PORT: String(opts.dashboardPort) } : {}), // only this page may use Pulse
        // Ensure the venv's Python is used
        VIRTUAL_ENV: opts.venvPath,
        PATH: join(opts.venvPath, process.platform === "win32" ? "Scripts" : "bin") +
          (process.platform === "win32" ? ";" : ":") +
          (process.env.PATH || ""),
      },
    }
  );

  prefixStream(child.stdout, "orchestrator", chalk.cyan);
  prefixStream(child.stderr, "orchestrator", chalk.cyan);

  return child;
}

/**
 * Starts the orchestrator and waits until it answers. An early end is noticed at
 * once, so the limit can be long: the first start on a slow computer takes a while.
 */
export async function startOrchestrator(opts: SpawnOptions, limitMs = 120_000): Promise<ChildProcess> {
  const child = spawnOrchestrator(opts);
  let ended = "";
  child.once("error", (err) => (ended = err.message));
  child.once("exit", (code) => (ended ||= `it ended with code ${code}, ${opts.background ? logPath(opts.projectRoot) : "the lines above"} say${opts.background ? "s" : ""} why`));

  const healthy = await waitForHealthy(`${apiUrl(opts.orchestratorPort)}/health`, limitMs, () => Boolean(ended));
  if (healthy && !ended) return child;
  const reason = ended || `it did not answer within ${limitMs / 1000} seconds`;
  if (child.pid && !ended) await killProcessTree(child.pid);
  throw new Error(reason);
}

// ─── Spawn Dashboard ───

/**
 * Start the pre-built Next.js dashboard in standalone mode.
 */
export function spawnDashboard(opts: SpawnOptions): ChildProcess {
  const standaloneRootServer = join(opts.dashboardDir, "server.js");
  const standaloneNextServer = join(opts.dashboardDir, ".next", "standalone", "server.js");
  const standaloneMonorepoServer = join(
    opts.dashboardDir,
    ".next",
    "standalone",
    "packages",
    "dashboard",
    "server.js"
  );

  let serverPath: string | null = null;
  if (existsSync(standaloneRootServer)) {
    serverPath = standaloneRootServer;
  } else if (existsSync(standaloneNextServer)) {
    serverPath = standaloneNextServer;
  } else if (existsSync(standaloneMonorepoServer)) {
    serverPath = standaloneMonorepoServer;
  }

  const useStandalone = Boolean(serverPath);

  let child: ChildProcess;

  if (useStandalone && serverPath) {
    const cwdDir = dirname(serverPath);
    child = spawn("node", [serverPath], {
      cwd: cwdDir,
      ...outputOf(opts, "a"),
      env: {
        ...process.env,
        PORT: String(opts.dashboardPort),
        HOSTNAME: HOST,
      },
    });
  } else {
    // Fallback: run `npx next start` from the dashboard directory
    const npx = process.platform === "win32" ? "npx.cmd" : "npx";
    child = spawn(npx, ["next", "start", "-H", HOST, "-p", String(opts.dashboardPort)], {
      cwd: opts.dashboardDir,
      ...outputOf(opts, "a"),
      env: { ...process.env },
      shell: process.platform === "win32",
    });
  }

  prefixStream(child.stdout, "dashboard", chalk.magenta);
  prefixStream(child.stderr, "dashboard", chalk.magenta);

  return child;
}

// ─── PID File Management ───

function getPidFilePath(projectRoot: string): string {
  return join(projectRoot, ".pulse", ".pid.json");
}

/**
 * Write PID info so `pulse stop` can find running processes.
 */
export async function writePidFile(
  projectRoot: string,
  info: PidInfo
): Promise<void> {
  const pidPath = getPidFilePath(projectRoot);
  await mkdir(dirname(pidPath), { recursive: true });
  await writeFile(pidPath, JSON.stringify(info, null, 2), "utf-8");
}

/**
 * Read PID info from the .pulse/.pid.json file.
 */
export async function readPidFile(
  projectRoot: string
): Promise<PidInfo | null> {
  const pidPath = getPidFilePath(projectRoot);

  if (!existsSync(pidPath)) {
    return null;
  }

  try {
    const content = await readFile(pidPath, "utf-8");
    return JSON.parse(content) as PidInfo;
  } catch {
    return null;
  }
}

/**
 * Clean up the PID file after shutdown.
 */
export async function removePidFile(projectRoot: string): Promise<void> {
  const pidPath = getPidFilePath(projectRoot);

  if (existsSync(pidPath)) {
    try {
      await unlink(pidPath);
    } catch (e: any) {
      if (e.code !== "ENOENT") {
        throw e;
      }
    }
  }
}

// ─── Process Killing ───

/**
 * Kill a process and all its children (cross-platform).
 */
export async function killProcessTree(pid: number): Promise<void> {
  return new Promise((resolve, reject) => {
    treeKill(pid, "SIGTERM", (err) => {
      if (err) {
        // Process might already be dead — that's fine
        resolve();
      } else {
        resolve();
      }
    });
  });
}

const IS_PULSE = /app\.main:app|dashboard.*server\.js|next start/;

/** How the processes with these numbers were started. The ones that ended are left out. */
async function commandLines(pids: number[]): Promise<Map<number, string>> {
  const onWindows = process.platform === "win32";
  const query = `Get-CimInstance Win32_Process -Filter '${pids.map((pid) => `ProcessId=${pid}`).join(" OR ")}'`;
  const { stdout } = onWindows
    ? await run("powershell", ["-NoProfile", "-Command", `${query} | ForEach-Object { "$($_.ProcessId) $($_.CommandLine)" }`], { windowsHide: true })
    : await run("ps", ["-o", "pid=,args=", "-p", pids.join(",")]).catch(() => ({ stdout: "" })); // "none of them" is an error
  return new Map(stdout.split("\n").map((line) => line.trim().match(/^(\d+) (.+)$/)).filter((m) => m !== null).map((m) => [Number(m[1]), m[2]]));
}

/**
 * Stops what `pulse start` wrote down and returns how much of it was running.
 * After a crash or a restart of the computer, another program can have got the
 * same number: only processes that really are Pulse are stopped.
 */
export async function stopPulse(projectRoot: string): Promise<number> {
  const info = await readPidFile(projectRoot);
  const pids = [info?.orchestratorPid, info?.dashboardPid].filter((pid): pid is number => Number.isInteger(pid));
  const started = pids.length ? await commandLines(pids) : new Map<number, string>();
  const ours = pids.filter((pid) => IS_PULSE.test(started.get(pid) ?? ""));
  for (const pid of ours) await killProcessTree(pid);
  await removePidFile(projectRoot);
  return ours.length;
}

// ─── Health Polling ───

/**
 * Polls a URL until it answers. Returns false when the time is over, or when
 * `ended` says that there is nothing left to wait for.
 */
export async function waitForHealthy(url: string, timeoutMs = 30_000, ended = () => false): Promise<boolean> {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline && !ended()) {
    try {
      if ((await fetch(url, { signal: AbortSignal.timeout(5000) })).ok) return true;
    } catch {
      // Server not ready yet — keep polling
    }
    await new Promise((resolve) => setTimeout(resolve, 500));
  }
  return false;
}
