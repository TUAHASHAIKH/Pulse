/**
 * Pulse CLI — System Prerequisite Checks
 *To validate that the system has all the necessary dependencies and configurations to run Pulse, this module provides a set of checks. It ensures that Python 3.11+, Docker (optional), required ports, and configuration files are present and accessible.
 * Validates that everything needed to run Pulse is available
 * before attempting to start. Provides clear, actionable errors.
 */

import { execFile } from "node:child_process";
import { promisify } from "node:util";
import { existsSync } from "node:fs";
import { join } from "node:path";
import net from "node:net";
import { findPython } from "./python.js";
import {
  printSuccess,
  printWarning,
  printError,
  printSectionHeader,
  PULSE_DIM,
} from "./ui.js";

const run = promisify(execFile);

// ─── Individual Checks ───

/**
 * Check that Python 3.11+ is installed and accessible.
 */
export async function checkPython(): Promise<boolean> {
  try {
    printSuccess(`Python ${(await findPython()).version}`);
    return true;
  } catch (err: unknown) {
    const message = err instanceof Error ? err.message : String(err);
    printError(message);
    return false;
  }
}

/** Docker Desktop can also be installed without running. While it starts, it takes a call but doesn't answer. */
export async function dockerState(): Promise<"running" | "stopped" | "missing"> {
  try {
    await run("docker", ["info"], { timeout: 10_000, windowsHide: true });
    return "running";
  } catch (err) {
    return (err as NodeJS.ErrnoException).code === "ENOENT" ? "missing" : "stopped";
  }
}

/**
 * Docker is optional — without it, the Repair Agent's fixes are not tested.
 */
export async function checkDocker(): Promise<boolean> {
  const state = await dockerState();
  if (state === "running") printSuccess("Docker available (sandbox enabled)");
  else if (state === "stopped") printWarning("Docker is not running — sandbox disabled until you start it");
  else {
    printWarning(
      "Docker not found — sandbox disabled\n" +
      "           Install: https://docker.com/products/docker-desktop/"
    );
  }
  return state === "running";
}

/**
 * Check that a TCP port is available (not in use).
 */
export async function checkPort(port: number): Promise<boolean> {
  return new Promise((resolve) => {
    const server = net.createServer();

    server.once("error", (err: NodeJS.ErrnoException) => {
      if (err.code === "EADDRINUSE") {
        printError(`Port ${port} is already in use`);
        resolve(false);
      } else {
        // Some other error — treat as available
        resolve(true);
      }
    });

    server.once("listening", () => {
      server.close();
      resolve(true);
    });

    server.listen(port, "127.0.0.1");
  });
}

/**
 * Check that .pulse/config.json exists in the project root.
 */
export function checkConfig(projectRoot: string): boolean {
  const configPath = join(projectRoot, ".pulse", "config.json");

  if (existsSync(configPath)) {
    printSuccess("Config loaded (.pulse/config.json)");
    return true;
  } else {
    printWarning(
      'No configuration found — run "pulse init"'
    );
    return false;
  }
}

// ─── Run All Checks ───

export interface PrereqResult {
  python: boolean;
  docker: boolean;
  orchestratorPort: boolean;
  dashboardPort: boolean;
  config: boolean;
}

/**
 * Run all prerequisite checks and print a summary.
 *
 * @returns Object with pass/fail status for each check.
 *          Only `python` is a hard requirement.
 */
export async function runAllChecks(
  projectRoot: string,
  orchestratorPort: number,
  dashboardPort: number
): Promise<PrereqResult> {
  printSectionHeader("System Check");

  const python = await checkPython();
  const docker = await checkDocker();

  const orchestratorPortOk = await checkPort(orchestratorPort);
  if (orchestratorPortOk) {
    printSuccess(`Port ${orchestratorPort} available (orchestrator)`);
  }

  const dashboardPortOk = await checkPort(dashboardPort);
  if (dashboardPortOk) {
    printSuccess(`Port ${dashboardPort} available (dashboard)`);
  }

  const config = checkConfig(projectRoot);

  console.log();

  return {
    python,
    docker,
    orchestratorPort: orchestratorPortOk,
    dashboardPort: dashboardPortOk,
    config,
  };
}
