/** Runs the real `pulse` command in a folder of its own, against a stand-in orchestrator. No AI, no Docker. */

import { execFileSync, spawn } from "node:child_process";
import { mkdirSync, mkdtempSync, realpathSync, writeFileSync } from "node:fs";
import { createServer } from "node:http";
import type { AddressInfo } from "node:net";
import { tmpdir } from "node:os";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

const PULSE = join(dirname(fileURLToPath(import.meta.url)), "..", "src", "index.ts");
// The settings of whoever runs the tests must not matter
const GIT = { GIT_CONFIG_GLOBAL: join(tmpdir(), "no-such-git-config"), GIT_CONFIG_NOSYSTEM: "1" };

export function git(folder: string, ...args: string[]): string {
  const me = ["-c", "user.name=Test", "-c", "user.email=test@example.com", "-c", "init.defaultBranch=main"];
  return execFileSync("git", [...me, ...args], { cwd: folder, env: { ...process.env, ...GIT }, encoding: "utf-8", stdio: ["ignore", "pipe", "pipe"] });
}

export function write(folder: string, files: Record<string, string>): void {
  for (const [name, text] of Object.entries(files)) {
    mkdirSync(dirname(join(folder, name)), { recursive: true });
    writeFileSync(join(folder, name), text);
  }
}

export function newFolder(): string {
  return realpathSync.native(mkdtempSync(join(tmpdir(), "pulse-cli-")));
}

/** A git repository with one commit. */
export function repository(files: Record<string, string> = { "app.py": "a = 1\n" }): string {
  const folder = newFolder();
  git(folder, "init", "-q");
  write(folder, files);
  git(folder, "add", "-A");
  git(folder, "commit", "-qm", "first");
  return folder;
}

export function pulse(args: string[], cwd: string, env: Record<string, string> = {}): Promise<{ code: number | null; out: string }> {
  return new Promise((resolve) => {
    const child = spawn(process.execPath, ["--import", import.meta.resolve("tsx"), PULSE, ...args], {
      cwd,
      env: { ...process.env, ...GIT, FORCE_COLOR: "0", ...env },
      stdio: ["ignore", "pipe", "pipe"],
    });
    let out = "";
    child.stdout.on("data", (text) => (out += text));
    child.stderr.on("data", (text) => (out += text));
    child.on("close", (code) => resolve({ code, out }));
  });
}

export interface Sent { path: string; body: Record<string, any> }

/** Answers every review with `body` and remembers what was sent. */
export async function orchestrator(body: unknown, status = 200): Promise<{ port: string; sent: Sent[]; close: () => void }> {
  const sent: Sent[] = [];
  const server = createServer((req, res) => {
    let text = "";
    req.on("data", (part) => (text += part));
    req.on("end", () => {
      const isReview = req.method === "POST";
      if (isReview) sent.push({ path: req.url!, body: JSON.parse(text) });
      res.writeHead(isReview ? status : 200, { "Content-Type": "application/json" });
      res.end(typeof body === "string" ? body : JSON.stringify(isReview ? body : { status: "ok" }));
    });
  });
  await new Promise<void>((ready) => server.listen(0, "127.0.0.1", ready));
  return { port: String((server.address() as AddressInfo).port), sent, close: () => server.close() };
}

export const finding = (more: Record<string, unknown> = {}) => ({
  file: "app.py", line: 7, severity: "warning", category: "sql-injection", title: "Query built from text", explanation: "Use parameters.", ...more,
});

export const review = (results: unknown[], more: Record<string, unknown> = {}) => ({ status: "completed", review_id: "r1", message: "", results, ...more });
