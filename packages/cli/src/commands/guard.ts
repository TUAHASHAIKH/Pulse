/**
 * Pulse CLI — `pulse guard`
 *
 * Watches live apps in Docker and reports problems; with --act it also restarts
 * them or rolls them back, and with --github it opens an issue in a private
 * repository. Needs no AI key and no `pulse start`: it runs until Ctrl+C.
 */

import { runModule } from "../utils/run-module.js";

export async function guardCommand(apps: string[], options: { interval: string; act?: boolean; github?: string }): Promise<void> {
  const args = ["--interval", options.interval, ...(options.act ? ["--act"] : []), ...(options.github ? ["--github", options.github] : []), "--", ...apps];
  await runModule("Pulse Guard", "app.sentinel", args);
}
