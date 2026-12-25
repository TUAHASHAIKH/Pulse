/**
 * Pulse CLI — `pulse status`
 *
 * Quick health check showing the state of all Pulse components:
 * orchestrator, dashboard, Docker, and configuration.
 */

import { existsSync } from "node:fs";
import { join } from "node:path";
import { health } from "../utils/api.js";
import { dockerState } from "../utils/prereqs.js";
import { printBanner, printStatusTable } from "../utils/ui.js";

// ─── Status Command ───

export async function statusCommand(options: {
  port?: number;
  dashboardPort?: number;
}): Promise<void> {
  const orchestratorPort = options.port || 8000;
  const dashboardPort = options.dashboardPort || 3000;
  const projectRoot = process.cwd();

  printBanner();

  const items: { label: string; status: string; detail?: string }[] = [];

  const [orchestrator, dashboard, docker] = await Promise.all([
    health(orchestratorPort),
    fetch(`http://127.0.0.1:${dashboardPort}`, { signal: AbortSignal.timeout(10_000) }).then((res) => res.ok, () => false),
    dockerState(),
  ]);

  // 1. Check orchestrator
  items.push(orchestrator
    ? { label: "Orchestrator", status: "running", detail: `localhost:${orchestratorPort}  uptime ${formatUptime(orchestrator.uptime_seconds)}` }
    : { label: "Orchestrator", status: "stopped", detail: "Not running" });

  // 2. Check dashboard
  items.push(dashboard
    ? { label: "Dashboard", status: "running", detail: `localhost:${dashboardPort}` }
    : { label: "Dashboard", status: "stopped", detail: "Not running" });

  // 3. Check Docker
  items.push(docker === "running"
    ? { label: "Docker", status: "running", detail: "Available (sandbox enabled)" }
    : { label: "Docker", status: "warning", detail: `Not ${docker === "missing" ? "found" : "running"} (sandbox disabled)` });

  // 4. Check config
  const configPath = join(projectRoot, ".pulse", "config.json");
  if (existsSync(configPath)) {
    items.push({
      label: "Config",
      status: "running",
      detail: ".pulse/config.json",
    });
  } else {
    items.push({
      label: "Config",
      status: "warning",
      detail: "Not found — run pulse init",
    });
  }

  printStatusTable(items);
}

// ─── Helpers ───

function formatUptime(seconds: number): string {
  if (seconds < 60) return `${Math.round(seconds)}s`;

  const hours = Math.floor(seconds / 3600);
  const minutes = Math.floor((seconds % 3600) / 60);

  if (hours > 0) {
    return `${hours}h ${minutes}m`;
  }
  return `${minutes}m`;
}
