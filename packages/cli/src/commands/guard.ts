/**
 * Pulse CLI — `pulse guard`
 *
 * Watches live apps in Docker or on Kubernetes and reports problems; with --act it also restarts
 * them or rolls them back, and with --github it opens an issue in a private
 * repository. Needs no AI key and no `pulse start`: it runs until Ctrl+C.
 */

import { runModule } from "../utils/run-module.js";

interface GuardOptions {
  interval: string;
  act?: boolean;
  github?: string;
  on: string;
  context?: string;
  namespace?: string;
}

export async function guardCommand(apps: string[], options: GuardOptions): Promise<void> {
  const args = [
    "--interval", options.interval,
    "--on", options.on,
    ...(options.context ? ["--context", options.context] : []),
    ...(options.namespace ? ["--namespace", options.namespace] : []),
    ...(options.act ? ["--act"] : []),
    ...(options.github ? ["--github", options.github] : []),
    "--", ...apps,
  ];
  await runModule("Pulse Guard", "app.sentinel", args);
}
