/**
 * Pulse CLI — `pulse cache`
 *
 * Shows or clears the LLM reply cache in .pulse/cache/llm. Works on the
 * files directly, so the orchestrator doesn't need to be running.
 */

import { existsSync } from "node:fs";
import { readdir, rm, stat } from "node:fs/promises";
import { join } from "node:path";
import { printError, printInfo, printSuccess } from "../utils/ui.js";

async function walk(dir: string): Promise<{ entries: number; bytes: number }> {
  let entries = 0;
  let bytes = 0;
  for (const item of await readdir(dir, { withFileTypes: true })) {
    const path = join(dir, item.name);
    if (item.isDirectory()) {
      const sub = await walk(path);
      entries += sub.entries;
      bytes += sub.bytes;
    } else if (item.name.endsWith(".json")) {
      entries += 1;
      bytes += (await stat(path)).size;
    }
  }
  return { entries, bytes };
}

function formatBytes(n: number): string {
  if (n < 1024) return `${n} B`;
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`;
  return `${(n / 1024 / 1024).toFixed(1)} MB`;
}

export async function cacheCommand(action: string): Promise<void> {
  const dir = join(process.cwd(), ".pulse", "cache", "llm");
  const exists = existsSync(dir);
  const { entries, bytes } = exists ? await walk(dir) : { entries: 0, bytes: 0 };

  if (action === "status") {
    printInfo(`${entries} cached LLM repl${entries === 1 ? "y" : "ies"} (${formatBytes(bytes)}) in .pulse/cache/llm`);
    return;
  }

  if (action === "clear") {
    if (!exists || entries === 0) {
      printInfo("The LLM cache is already empty.");
      return;
    }
    await rm(dir, { recursive: true, force: true });
    printSuccess(`Cleared ${entries} cached LLM repl${entries === 1 ? "y" : "ies"} (${formatBytes(bytes)}).`);
    return;
  }

  printError(`Unknown action "${action}". Use: pulse cache status | pulse cache clear`);
  process.exit(1);
}
