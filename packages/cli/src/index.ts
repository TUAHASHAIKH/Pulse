#!/usr/bin/env node

// Starting the Pulse CLI from the command line. This file is the entry point for the Pulse CLI application, which provides various commands for managing code reviews and related tasks. The CLI is built using the Commander.js library, which simplifies the creation of command-line interfaces in Node.js.


/**
 * Pulse CLI — Entry Point
 *
 * The single command that makes Pulse a developer tool:
 *
 *   pulse start    → boots orchestrator and dashboard
 *   pulse init     → interactive setup wizard
 *   pulse review   → trigger a review from the terminal
 *   pulse review --push → pre-push gate (auto-start, dashboard, confirm)
 *   pulse review --ci   → CI mode: exit codes, --sarif / --json output files
 *   pulse hooks    → manage Git hooks for automatic reviews
 *   pulse stop     → graceful shutdown
 *   pulse status   → health check
 *
 * Install globally:  npm i -g pulse-agent
 * Or use directly:   npx pulse-agent start
 */

import { Command } from "commander";
import { startCommand } from "./commands/start.js";
import { initCommand } from "./commands/init.js";
import { reviewCommand } from "./commands/review.js";
import { ciReviewCommand } from "./commands/ci.js";
import { stopCommand } from "./commands/stop.js";
import { statusCommand } from "./commands/status.js";
import { guardCommand } from "./commands/guard.js";
import { healCommand } from "./commands/heal.js";
import { hooksCommand } from "./commands/hooks.js";
import { cacheCommand } from "./commands/cache.js";
import { printError, printInfo } from "./utils/ui.js";
import { getCliVersion } from "./utils/version.js";

const program = new Command();

program
  .name("pulse")
  .description(
    "🫀 Pulse — AI-powered code review from your terminal.\n" +
    "Security, performance, and quality agents on every PR."
  )
  .version(getCliVersion());

// ─── pulse start ───

program
  .command("start")
  .description("Start the Pulse orchestrator and dashboard")
  .option("-p, --port <port>", "Orchestrator port", "8000")
  .option("-d, --dashboard-port <port>", "Dashboard port", "3000")
  .option("--no-dashboard", "Start orchestrator only (no dashboard)")
  .action(async (opts) => {
    await startCommand({
      port: parseInt(opts.port, 10),
      dashboardPort: parseInt(opts.dashboardPort, 10),
      noDashboard: opts.dashboard === false,
    });
  });

// ─── pulse init ───

program
  .command("init")
  .description("Set up Pulse for this project (interactive wizard)")
  .option("--force", "Overwrite existing configuration")
  .action(async (opts) => {
    await initCommand({ force: opts.force });
  });

// ─── pulse review ───

program
  .command("review")
  .description("Trigger a code review")
  .option("--pr <ref>", "Review a GitHub PR (owner/repo#123, or its address)")
  .option("--all", "Full repository audit — scan all source files, not just git diff")
  .option("--force", "Re-scan all files even if unchanged since last audit (use with --all)")
  .option("--push", "Pre-push gate: auto-start dashboard, review changes, confirm push")
  .option("-p, --port <port>", "Orchestrator port", "8000")
  .option("--ci", "Non-interactive: plain output, exit code 1 on findings, 2 if the review can't run")
  .option("--base <ref>", "Review <ref>...HEAD (e.g. origin/main) — implies --ci")
  .option("--fail-on <severity>", "critical | warning | info | none (default critical) — implies --ci")
  .option("--sarif <file>", "Write SARIF 2.1.0 for GitHub code scanning — implies --ci")
  .option("--json <file>", "Write the raw review result as JSON — implies --ci")
  .action(async (opts) => {
    if (opts.ci || opts.base || opts.failOn || opts.sarif || opts.json) {
      await ciReviewCommand({
        pr: opts.pr,
        port: parseInt(opts.port, 10),
        base: opts.base,
        failOn: opts.failOn,
        sarif: opts.sarif,
        json: opts.json,
      });
      return;
    }
    await reviewCommand({
      pr: opts.pr,
      port: parseInt(opts.port, 10),
      all: opts.all,
      force: opts.force,
      push: opts.push,
    });
  });

// ─── pulse guard ───

program
  .command("guard")
  .description("Watch live apps in Docker or Kubernetes and report problems")
  .argument("[apps...]", "Names of containers or Deployments (default: those labelled pulse.guard=true)")
  .option("--act", "Really restart or roll back these apps (default: only report)")
  .option("--on <platform>", "Where the apps run: docker or kubernetes", "docker")
  .option("--context <name>", "Kubernetes: the cluster (default: the one kubectl uses now)")
  .option("--namespace <name>", "Kubernetes: the namespace (default: default)")
  .option("--github <owner/name>", "Also open an issue in this private repository")
  .option("--interval <seconds>", "Seconds between checks", "3")
  .action(async (apps: string[], opts) => {
    await guardCommand(apps, opts);
  });

// ─── pulse heal ───

program
  .command("heal")
  .description("Write and test a code fix for a crash that Guard saved")
  .argument("[incident]", "Incident id (default: the newest one that needs a code fix)")
  .option("--code <folder>", "The app's git repository (default: this folder)")
  .option("--issue <number>", "Repair the crash in this GitHub issue and open a pull request")
  .option("--github <owner/name>", "The private repository with that issue")
  .action(async (incident: string | undefined, opts) => {
    await healCommand(incident, opts);
  });

// ─── pulse hooks ───

program
  .command("hooks")
  .description("Manage Git hooks for automatic reviews")
  .argument("<action>", "install | uninstall | status")
  .action(async (action: string) => {
    await hooksCommand(action);
  });

// ─── pulse cache ───

program
  .command("cache")
  .description("Show or clear the cached LLM replies (.pulse/cache/llm)")
  .argument("<action>", "status | clear")
  .action(async (action: string) => {
    await cacheCommand(action);
  });

// ─── pulse stop ───

program
  .command("stop")
  .description("Stop all running Pulse processes")
  .action(async () => {
    await stopCommand();
  });

// ─── pulse status ───

program
  .command("status")
  .description("Check the status of Pulse components")
  .option("-p, --port <port>", "Orchestrator port", "8000")
  .option("-d, --dashboard-port <port>", "Dashboard port", "3000")
  .action(async (opts) => {
    await statusCommand({
      port: parseInt(opts.port, 10),
      dashboardPort: parseInt(opts.dashboardPort, 10),
    });
  });

// ─── Parse & Run ───

program.parseAsync().catch((err: unknown) => {
  if (err instanceof Error && err.name === "ExitPromptError") { // Ctrl+C at a question
    console.log();
    printInfo("Cancelled.");
    process.exit(130);
  }
  printError(err instanceof Error ? err.message : String(err));
  process.exit(1);
});
