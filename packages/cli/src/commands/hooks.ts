/**
 * Pulse CLI — `pulse hooks`
 *
 * Manage Git hooks for automatic code reviews.
 *
 *   pulse hooks install    → installs a pre-push hook that triggers Pulse review
 *   pulse hooks uninstall  → removes the pre-push hook
 *   pulse hooks status     → checks if the hook is installed
 *
 * The pre-push hook calls `pulse review --push`, which:
 *   1. Auto-starts the orchestrator + dashboard (if not already running)
 *   2. Opens the dashboard in the browser
 *   3. Runs the review and streams findings to the dashboard
 *   4. Asks the user "Continue pushing? [Y/n]" in the terminal
 */

import { existsSync } from "node:fs";
import { readFile, writeFile, unlink, mkdir, chmod } from "node:fs/promises";
import { dirname, join, resolve } from "node:path";
import chalk from "chalk";
import { git } from "../utils/git.js";
import { readJson } from "../utils/json.js";
import {
  printBanner,
  printCompactBanner,
  printSuccess,
  printWarning,
  printError,
  printInfo,
  printHookStatus,
  printInfoBox,
  PULSE_CYAN,
  PULSE_DIM,
  PULSE_GRAY,
} from "../utils/ui.js";

// ─── Constants ───

const HOOK_MARKER = "# pulse-auto-review";

const HOOK_CONTENT = `#!/bin/sh
${HOOK_MARKER}
# 🫀 Pulse AI — Pre-Push Code Review
# Installed by: pulse hooks install
# Remove with:  pulse hooks uninstall
#
# This hook runs Pulse review before every git push.
# It auto-starts the dashboard, shows findings, and
# asks you to confirm before the push proceeds.

if ! command -v pulse >/dev/null 2>&1; then
  echo "Pulse was not found, so this push is not reviewed. Install it: npm install -g pulse-agent" >&2
  exit 0
fi

# What is being pushed: git tells its hooks, one line per branch
PULSE_PUSHED_REFS=$(cat)
export PULSE_PUSHED_REFS

# Questions are answered in the terminal. The push button of an editor has none:
# the default answers count then
if ( : < /dev/tty ) 2>/dev/null; then
  exec < /dev/tty
fi

pulse review --push
`;

// ─── Hooks Command ───

export async function hooksCommand(action: string): Promise<void> {
  const hookPath = await prePushPath();
  if (!hookPath) {
    printError("Not a git repository. Run this command inside a git project.");
    process.exit(1);
  }

  switch (action) {
    case "install":
      await installHook(hookPath);
      break;
    case "uninstall":
      await uninstallHook(hookPath);
      break;
    case "status":
      await showHookStatus(hookPath);
      break;
    default:
      printError(`Unknown action: ${action}`);
      printInfo("Usage: pulse hooks <install|uninstall|status>");
      process.exit(1);
  }
}

/** `pulse review --push` reads this in the main folder of the repository, where git starts the hook. */
async function settingsPath(): Promise<string> {
  return join((await git(process.cwd(), "rev-parse", "--show-toplevel")).trim(), ".pulse", "settings.json");
}

/** Without this setting, which is off at first, the hook lets every push pass without a review. */
async function switchOn(): Promise<void> {
  const path = await settingsPath();
  const settings = await readJson(path);
  if (settings?.auto_review_push) return;
  await mkdir(dirname(path), { recursive: true });
  await writeFile(path, JSON.stringify({ ...settings, auto_review_push: true }, null, 2), "utf-8");
}

/** Where git looks for the hook. Not always .git/hooks: worktrees and tools like husky have their own place. */
async function prePushPath(): Promise<string | null> {
  try {
    return resolve((await git(process.cwd(), "rev-parse", "--git-path", "hooks/pre-push")).trim());
  } catch {
    return null;
  }
}

// ─── Install ───

/** For `pulse init`: whether the hook of Pulse is there now. */
export async function installHere(): Promise<boolean> {
  const hookPath = await prePushPath();
  return hookPath !== null && installHook(hookPath);
}

async function installHook(hookPath: string): Promise<boolean> {
  printBanner();

  await switchOn();
  const existing = existsSync(hookPath) ? await readFile(hookPath, "utf-8") : "";
  if (existing === HOOK_CONTENT) {
    printSuccess("Pre-push hook is already installed.");
    console.log();
    return true;
  }

  if (existing && !existing.includes(HOOK_MARKER)) {
    // There's an existing non-Pulse hook — don't overwrite it
    printWarning(
      "A pre-push hook already exists and was not created by Pulse."
    );
    console.log();
    printInfo("To avoid conflicts, add this line to your existing hook:");
    console.log();
    console.log(`    ${chalk.bold("pulse review --push || exit $?")}`);
    console.log();
    return false;
  }

  // Create hooks directory if it doesn't exist
  await mkdir(dirname(hookPath), { recursive: true });

  // Write the hook file
  await writeFile(hookPath, HOOK_CONTENT, "utf-8");

  // Make it executable (Unix/macOS — no-op on Windows)
  try {
    await chmod(hookPath, 0o755);
  } catch {
    // chmod may fail on Windows — that's fine, git handles it
  }

  printInfoBox(existing ? "HOOK UPDATED" : "HOOK INSTALLED", [
    { key: "Type", value: "pre-push", color: "cyan" },
    { key: "Location", value: hookPath, color: "dim" },
    { key: "Trigger", value: "every git push", color: "green" },
  ]);

  console.log();
  printInfo("Pulse will review code before every push");
  printInfo("Dashboard will open in your browser with live findings");
  console.log();
  console.log(`  ${PULSE_DIM("Disable:")}  ${chalk.bold("pulse hooks uninstall")}`);
  console.log(`  ${PULSE_DIM("Toggle:")}   ${chalk.bold("auto_review_push")} in .pulse/settings.json`);
  console.log();
  return true;
}

// ─── Uninstall ───

async function uninstallHook(hookPath: string): Promise<void> {
  printBanner();

  if (!existsSync(hookPath)) {
    printInfo("No pre-push hook is installed.");
    console.log();
    return;
  }

  const content = await readFile(hookPath, "utf-8");

  if (!content.includes(HOOK_MARKER)) {
    printWarning("The existing pre-push hook was not created by Pulse.");
    printInfo(`Not removing it. Edit ${hookPath} manually if needed.`);
    console.log();
    return;
  }

  await unlink(hookPath);

  printSuccess("Pre-push hook removed");
  printInfo("Pulse will no longer review code before pushing");
  console.log();
}

// ─── Status ───

async function showHookStatus(hookPath: string): Promise<void> {
  printBanner();

  if (!existsSync(hookPath)) {
    printHookStatus(false, false);
    printInfo("Run `pulse hooks install` to enable automatic reviews");
    return;
  }

  const content = await readFile(hookPath, "utf-8");

  if (content.includes(HOOK_MARKER)) {
    const settings = await readJson(await settingsPath());
    printHookStatus(true, true, Boolean(settings?.auto_review_push));
  } else {
    printHookStatus(true, false);
  }
}
