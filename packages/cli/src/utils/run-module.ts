/** Runs a part of the orchestrator (`python -m app.…`) in this terminal until it ends or Ctrl+C. */

import { spawn } from "node:child_process";
import { join } from "node:path";
import { resolvePaths } from "./paths.js";
import { ensureVenv, getVenvPython, installDeps } from "./python.js";
import { createSpinner, printError } from "./ui.js";

export async function runModule(name: string, module: string, args: string[]): Promise<void> {
  const projectRoot = process.cwd();
  const { orchestratorDir } = resolvePaths();

  const spinner = createSpinner(`Preparing ${name}...`);
  spinner.start();
  let python: string;
  try {
    const venvPath = await ensureVenv(projectRoot);
    await installDeps(venvPath, join(orchestratorDir, "requirements.txt"), (text) => spinner.start(text));
    python = getVenvPython(venvPath);
    spinner.succeed(`${name} is ready`);
  } catch (err: unknown) {
    spinner.fail(`Could not prepare Python: ${err instanceof Error ? err.message : String(err)}`);
    process.exit(1);
  }

  const child = spawn(python, ["-m", module, ...args], {
    cwd: orchestratorDir,
    stdio: "inherit",
    env: { ...process.env, PULSE_PROJECT_ROOT: projectRoot },
  });
  child.on("error", (err) => {
    printError(`${name} could not start: ${err.message}`);
    process.exit(1);
  });
  // Ctrl+C reaches the child too: let it finish, then leave with it
  process.on("SIGINT", () => {});
  process.on("SIGTERM", () => child.kill());
  child.on("exit", (code) => process.exit(code ?? 0));
}
