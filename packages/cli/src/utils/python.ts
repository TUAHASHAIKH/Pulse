/**
 * Pulse CLI — Python Environment Management
 *
 * Handles finding Python, creating venvs, and installing pip dependencies.
 * The orchestrator is a Python FastAPI app — the CLI manages its environment
 * so the user never has to touch pip or venv manually.
 */

import { execFile } from "node:child_process";
import { createHash } from "node:crypto";
import { existsSync } from "node:fs";
import { mkdir, readFile, rm, writeFile } from "node:fs/promises";
import { join } from "node:path";
import { promisify } from "node:util";

const run = promisify(execFile);

const CANDIDATES = process.platform === "win32"
  ? [["python"], ["python3"], ["py", "-3"]]
  : [["python3"], ["python"], ["python3.13"], ["python3.12"], ["python3.11"]];

// ─── Find Python ───

/** The first Python 3.11+ on this computer: how to start it, and its version. */
export async function findPython(): Promise<{ command: string; args: string[]; version: string }> {
  for (const [command, ...args] of CANDIDATES) {
    try {
      const { stdout } = await run(command, [...args, "-c", "import sys; print('%d.%d.%d' % sys.version_info[:3])"], { windowsHide: true });
      const [major, minor] = stdout.trim().split(".").map(Number);
      if (major === 3 && minor >= 11) return { command, args, version: stdout.trim() };
    } catch {
      // This candidate doesn't exist or failed — try next
    }
  }
  throw new Error(
    "Python 3.11+ is required but was not found.\n" +
    "  Install it from: https://www.python.org/downloads/\n" +
    "  Make sure it's in your PATH."
  );
}

// ─── Venv Management ───

export function getVenvPython(venvPath: string): string {
  return process.platform === "win32" ? join(venvPath, "Scripts", "python.exe") : join(venvPath, "bin", "python");
}

/**
 * The Python environment in `.pulse/.venv/`. Made when it isn't there, and made
 * anew when it doesn't work: its creation was interrupted, or the Python it
 * came from is gone.
 */
export async function ensureVenv(projectRoot: string): Promise<string> {
  const pulseDir = join(projectRoot, ".pulse");
  await mkdir(pulseDir, { recursive: true });
  // Saved reviews and crash logs must not get into git, also when `pulse init` was never run
  await writeFile(join(pulseDir, ".gitignore"), "*\n", { flag: "wx" }).catch(() => {}); // there already

  const venvPath = join(pulseDir, ".venv");
  if (existsSync(getVenvPython(venvPath))) {
    try {
      await run(getVenvPython(venvPath), ["-c", "import pip"], { windowsHide: true });
      return venvPath;
    } catch {
      // doesn't work any more
    }
  }
  const { command, args } = await findPython();
  await run(command, [...args, "-m", "venv", "--clear", venvPath], { windowsHide: true });
  return venvPath;
}

// ─── Dependency Installation ───

/**
 * Installs requirements.txt, unless exactly this list is installed already.
 * Returns whether it had to; `say` is told before the long wait. pip runs as a
 * module of Python: pip.exe stops working when the project folder is moved or
 * renamed.
 */
export async function installDeps(venvPath: string, requirementsPath: string, say: (text: string) => void): Promise<boolean> {
  const wanted = createHash("sha256").update(await readFile(requirementsPath)).digest("hex");
  const noted = join(venvPath, ".deps-hash"); // in the environment itself: a new one has to be filled again
  const installed = existsSync(noted) ? await readFile(noted, "utf-8") : "";
  if (installed.trim() === wanted) return false;

  say("Installing the Python packages. This is only needed the first time and takes a few minutes...");
  try {
    await run(getVenvPython(venvPath), ["-m", "pip", "install", "--disable-pip-version-check", "-r", requirementsPath], {
      windowsHide: true,
      maxBuffer: 1024 * 1024 * 10, // 10MB — pip can be verbose
    });
  } catch (err) {
    const { stderr, message } = err as Error & { stderr?: string };
    throw new Error((stderr?.trim() || message).split("\n").slice(-6).join("\n")); // the reason comes last
  }

  await writeFile(noted, wanted, "utf-8");
  await rm(join(venvPath, "..", ".deps-hash"), { force: true }); // where older versions noted it
  return true;
}
