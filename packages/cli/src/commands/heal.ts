/**
 * Pulse CLI — `pulse heal`
 *
 * Takes a crash that Guard saved, finds the code it came from, and has the
 * Repair Agent write and test a fix. The fix goes to a local branch only.
 * Uses the AI key from `pulse init`.
 */

import { runModule } from "../utils/run-module.js";

export async function healCommand(incident: string | undefined, options: { code?: string }): Promise<void> {
  process.env.LOG_LEVEL ||= "ERROR"; // the command prints its own progress
  const args = [...(options.code ? ["--code", options.code] : []), ...(incident ? ["--", incident] : [])];
  await runModule("Pulse Heal", "app.heal", args);
}
