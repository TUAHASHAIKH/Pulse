/**
 * Pulse CLI — `pulse guard`
 *
 * Watches live apps in Docker and reports problems; with --act it also restarts
 * them or rolls them back. Needs no AI key and does
 * not need `pulse start`: it runs until Ctrl+C.
 */

import { runModule } from "../utils/run-module.js";

export async function guardCommand(apps: string[], options: { interval: string; act?: boolean }): Promise<void> {
  const args = ["--interval", options.interval, ...(options.act ? ["--act"] : []), "--", ...apps];
  await runModule("Pulse Guard", "app.sentinel", args);
}
