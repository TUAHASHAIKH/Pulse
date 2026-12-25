/**
 * Pulse CLI — Where the Orchestrator and the Dashboard Are
 */

import { existsSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

const HERE = fileURLToPath(import.meta.url);
const PACKAGE = join(dirname(HERE), "..", "..");   // both dist/utils/ and src/utils/ are two levels down
const MONOREPO = join(PACKAGE, "..");               // packages/, when working on Pulse itself

/**
 * The npm package holds both, built and copied by scripts/prepare.ts. Started
 * from source, the orchestrator next door is used: the copy can be an old one.
 */
export function resolvePaths(): { orchestratorDir: string; dashboardDir: string } {
  const orchestrators = [join(PACKAGE, "orchestrator"), join(MONOREPO, "orchestrator")];
  if (HERE.endsWith(".ts")) orchestrators.reverse();
  const orchestratorDir = orchestrators.find((dir) => existsSync(join(dir, "app")));
  if (!orchestratorDir) {
    throw new Error(
      "Could not find the orchestrator package. " +
      "Make sure you're running from a Pulse project or the package is installed correctly."
    );
  }
  const dashboardDir = [join(PACKAGE, "dashboard"), join(MONOREPO, "dashboard")].find((dir) => existsSync(dir));
  return { orchestratorDir, dashboardDir: dashboardDir ?? "" };
}
