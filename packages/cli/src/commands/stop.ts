/**
 * Pulse CLI — `pulse stop`
 *
 * Gracefully stop all running Pulse processes.
 * Reads their numbers from .pulse/.pid.json.
 */

import { stopPulse } from "../utils/process.js";
import { createSpinner, printBanner, printShutdown } from "../utils/ui.js";

// ─── Stop Command ───

export async function stopCommand(): Promise<void> {
  printBanner();

  const spinner = createSpinner("Stopping Pulse...");
  spinner.start();
  try {
    if (await stopPulse(process.cwd())) {
      spinner.succeed("All processes terminated");
      printShutdown();
    } else {
      spinner.info("Pulse is not running here. Run this in the folder where you started it.");
    }
  } catch (err: unknown) {
    spinner.fail(`Error stopping Pulse: ${err instanceof Error ? err.message : String(err)}`);
    process.exitCode = 1;
  }
}
