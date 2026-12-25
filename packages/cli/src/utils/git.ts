/**
 * Pulse CLI — Git
 */

import { execFile } from "node:child_process";
import { promisify } from "node:util";

const run = promisify(execFile);

/** Runs git without a shell, so the name of a branch or a folder can hold any character. */
export async function git(folder: string, ...args: string[]): Promise<string> {
  return (await run("git", args, { cwd: folder, windowsHide: true })).stdout;
}

/** Whether a git command that answers with its exit code says yes. */
export async function gitSays(folder: string, ...args: string[]): Promise<boolean> {
  try {
    await git(folder, ...args);
    return true;
  } catch {
    return false;
  }
}
