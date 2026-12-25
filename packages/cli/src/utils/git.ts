/**
 * Pulse CLI — Git
 */

import { execFile } from "node:child_process";
import { promisify } from "node:util";

const run = promisify(execFile);
const LARGEST_MB = 100;

/** Runs git without a shell, so the name of a branch or a folder can hold any character. */
export async function git(folder: string, ...args: string[]): Promise<string> {
  try {
    return (await run("git", args, { cwd: folder, windowsHide: true, maxBuffer: LARGEST_MB * 1024 * 1024 })).stdout;
  } catch (err) {
    const { code, stderr } = err as { code?: unknown; stderr?: string };
    if (code === "ENOENT") throw new Error("git was not found. Install it from https://git-scm.com");
    if (code === "ERR_CHILD_PROCESS_STDIO_MAXBUFFER") throw new Error(`the change is larger than ${LARGEST_MB} MB`);
    throw new Error(stderr?.trim().replace(/^(fatal|error): /, "") || String(err));
  }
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

/** The main folder of the repository, where the paths in a diff start. */
export async function gitRoot(): Promise<string> {
  return (await git(process.cwd(), "rev-parse", "--show-toplevel")).trim();
}

// ─── What Changed ───

const EMPTY_TREE = "4b825dc642cb6eb9a060e54bf8d69288fbee4904"; // git's name for "no files at all"

/** Colours, other prefixes or an external program from the user's git settings would make a diff unreadable. */
function diff(root: string, ...what: string[]): Promise<string> {
  return git(
    root, "-c", "core.quotepath=off", "-c", "diff.relative=false", "diff", "--unified=3",
    "--no-color", "--no-ext-diff", "--no-textconv", "--src-prefix=a/", "--dst-prefix=b/", ...what, "--",
  );
}

const exists = (root: string, commit: string) => gitSays(root, "rev-parse", "-q", "--verify", `${commit}^{commit}`);

/** The staged changes, or else everything that is not committed yet. */
export async function localChanges(root: string): Promise<{ diff: string; staged: boolean }> {
  const staged = await diff(root, "--cached");
  if (staged) return { diff: staged, staged: true };
  return { diff: (await exists(root, "HEAD")) ? await diff(root, "HEAD") : "", staged: false };
}

/** Files that git doesn't know yet: no diff shows them. */
export async function newFiles(root: string): Promise<string[]> {
  const names = await git(root, "ls-files", "--others", "--exclude-standard", "-z");
  return names.split("\0").filter((name) => name && !name.startsWith(".pulse/"));
}

/** Everything since the branch left `base`. */
export async function changesSince(root: string, base: string): Promise<string> {
  if (base.startsWith("-")) throw new Error(`"${base}" is not the name of a branch`);
  try {
    return await diff(root, `${base}...HEAD`);
  } catch (err) {
    throw new Error(`can't compare with "${base}": ${(err as Error).message}${await shortClone(root)}`);
  }
}

export async function lastCommit(root: string): Promise<string> {
  if (!(await exists(root, "HEAD"))) return "";
  if (await exists(root, "HEAD~1")) return diff(root, "HEAD~1", "HEAD");
  const hint = await shortClone(root);
  if (hint) throw new Error(`there is nothing to compare the last commit with.${hint}`);
  return diff(root, EMPTY_TREE, "HEAD");
}

/**
 * Everything a push publishes: all commits that no remote has yet, not only the
 * last one. `refs` is what git tells its pre-push hook, one line per branch:
 * <name here> <commit here> <name there> <commit there now>, zeros for none.
 */
export async function pushedChanges(root: string, refs = "HEAD HEAD"): Promise<string> {
  const known: string[] = [];
  let changes = "";
  for (const line of refs.split("\n")) {
    const [, commit, , there] = line.trim().split(/\s+/);
    if (!commit || /^0+$/.test(commit)) continue; // no line, or a branch that is deleted there
    if (there && (await exists(root, there))) known.push(there);

    const fresh = (await git(root, "rev-list", "--topo-order", commit, "--not", "--remotes", ...known)).trim();
    if (!fresh) continue;
    const before = `${fresh.split("\n").at(-1)}^`;
    changes += await diff(root, (await exists(root, before)) ? before : EMPTY_TREE, commit);
    known.push(commit); // a tag for the same commit adds nothing
  }
  return changes;
}

/** CI systems often fetch the last commit only. A hint for that case, or nothing. */
async function shortClone(root: string): Promise<string> {
  const short = (await git(root, "rev-parse", "--is-shallow-repository")).trim() === "true";
  return short ? " Only a part of the history is here: in GitHub Actions, give actions/checkout `fetch-depth: 0`." : "";
}

/** Reads "owner/repo#123", or the address of the pull request as the browser shows it. */
export function pullRequest(text: string): { repo: string; pr_number: number } {
  const match = text.trim().match(/^(?:https?:\/\/(?:www\.)?github\.com\/)?([\w.-]+\/[\w.-]+?)(?:#|\/pull\/)(\d+)(?:[/?#].*)?$/);
  if (!match) throw new Error(`"${text}" is not a pull request. Use owner/repo#123, or its address on GitHub.`);
  return { repo: match[1], pr_number: Number(match[2]) };
}
