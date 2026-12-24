/**
 * Pulse CLI — `pulse guard`
 *
 * Watches live apps in Docker and reports problems; with --act it also restarts
 * them or rolls them back. Needs no AI key and does
 * not need `pulse start`: it runs until Ctrl+C.
 */

import { spawn } from "node:child_process";
import { join } from "node:path";
import { ensureVenv, getVenvPython, installDeps } from "../utils/python.js";
import { createSpinner, printError } from "../utils/ui.js";
import { resolvePaths } from "./start.js";

export async function guardCommand(apps: string[], options: { interval: string; act?: boolean }): Promise<void> {
  const projectRoot = process.cwd();
  const { orchestratorDir } = resolvePaths();

  const spinner = createSpinner("Preparing Pulse Guard...");
  spinner.start();
  let python: string;
  try {
    const venvPath = await ensureVenv(projectRoot);
    await installDeps(venvPath, join(orchestratorDir, "requirements.txt"));
    python = getVenvPython(venvPath);
    spinner.succeed("Pulse Guard is ready");
  } catch (err: unknown) {
    spinner.fail(`Could not prepare Python: ${err instanceof Error ? err.message : String(err)}`);
    process.exit(1);
  }

  const args = ["-m", "app.sentinel", "--interval", options.interval, ...(options.act ? ["--act"] : []), "--", ...apps];
  const child = spawn(python, args, {
    cwd: orchestratorDir,
    stdio: "inherit",
    env: { ...process.env, PULSE_PROJECT_ROOT: projectRoot },
  });
  child.on("error", (err) => {
    printError(`Guard could not start: ${err.message}`);
    process.exit(1);
  });
  // Ctrl+C reaches Guard too: let it finish, then leave with it
  process.on("SIGINT", () => {});
  process.on("SIGTERM", () => child.kill());
  child.on("exit", (code) => process.exit(code ?? 0));
}
