import assert from "node:assert/strict";
import { execFile, spawn } from "node:child_process";
import { existsSync, readFileSync } from "node:fs";
import { createServer } from "node:net";
import type { AddressInfo } from "node:net";
import { dirname, join } from "node:path";
import { describe, test } from "node:test";
import { setTimeout as sleep } from "node:timers/promises";
import { fileURLToPath } from "node:url";
import { promisify } from "node:util";
import { killProcessTree, startOrchestrator } from "../src/utils/process.js";
import { newFolder, pulse, write } from "./helpers.js";

const run = promisify(execFile);

// Any environment with uvicorn: the one for working on the orchestrator
const venvPath = join(dirname(fileURLToPath(import.meta.url)), "..", "..", "orchestrator", ".venv");
const skip = existsSync(venvPath) ? false : "needs packages/orchestrator/.venv";

const ANSWERS = `import json, os
async def app(scope, receive, send):
    if scope["type"] != "http": return
    await send({"type": "http.response.start", "status": STATUS, "headers": []})
    await send({"type": "http.response.body", "body": json.dumps(dict(os.environ)).encode()})
`;

/** A small Python program in the place of the orchestrator, and how to start it. */
async function standIn(program: string) {
  const orchestratorDir = newFolder();
  write(orchestratorDir, { "app/main.py": program });
  const probe = createServer().listen(0, "127.0.0.1");
  await new Promise((ready) => probe.once("listening", ready));
  const orchestratorPort = (probe.address() as AddressInfo).port;
  await new Promise((closed) => probe.close(closed));
  return { projectRoot: join(orchestratorDir, "my project"), orchestratorPort, dashboardPort: 3456, venvPath, orchestratorDir, dashboardDir: "" };
}
async function start(program: string, limitMs?: number) {
  const options = await standIn(program);
  return { child: await startOrchestrator(options, limitMs), port: options.orchestratorPort, projectRoot: options.projectRoot };
}
const alive = (pid: number) => { try { return process.kill(pid, 0); } catch { return false; } };

describe("starting and stopping", { skip, concurrency: 2 }, () => {
  test("the orchestrator learns the project and the port of the dashboard", async () => {
    const { child, port, projectRoot } = await start(ANSWERS.replace("STATUS", "200"));
    const env = await (await fetch(`http://127.0.0.1:${port}/health`)).json() as Record<string, string>;
    await killProcessTree(child.pid!);
    assert.deepEqual([env.PULSE_PROJECT_ROOT, env.DASHBOARD_PORT], [projectRoot, "3456"]);
  });

  test("a crash at the start is noticed at once", async () => {
    const begin = Date.now();
    await assert.rejects(start("raise SystemExit('a package is missing')"), /ended with code 1/);
    assert.ok(Date.now() - begin < 15_000);
  });

  test("an orchestrator that never answers is not left running", async () => {
    const pid = join(newFolder(), "pid");
    const program = `import os; open(r"${pid}", "w").write(str(os.getpid()))\n` + ANSWERS.replace("STATUS", "500");
    for (const limitMs of [6000, 30_000]) {
      await assert.rejects(start(program, limitMs), /did not answer/);
      if (existsSync(pid)) break; // on a busy computer it had not even begun
    }
    await sleep(500);
    assert.equal(alive(Number(readFileSync(pid, "utf-8"))), false);
  });

  test("Pulse in the background outlives the command that started it", async () => {
    const options = { ...await standIn(ANSWERS.replace("STATUS", "200")), background: true };
    const { stdout } = await run(process.execPath, ["--import", "tsx", "--input-type=module", "-e", `
      import { startOrchestrator } from ${JSON.stringify(new URL("../src/utils/process.ts", import.meta.url).href)};
      console.log("pid", (await startOrchestrator(${JSON.stringify(options)})).pid);
      process.exit(0);`]);
    await sleep(1000);
    const answers = await fetch(`http://127.0.0.1:${options.orchestratorPort}/`).then((res) => res.ok, () => false);
    await killProcessTree(Number(stdout.match(/pid (\d+)/)![1]));
    assert.ok(answers);
    assert.match(readFileSync(join(options.projectRoot, ".pulse", "pulse.log"), "utf-8"), /Uvicorn running/);
  });

  test("pulse stop ends Pulse and nothing else", async () => {
    const other = spawn(process.execPath, ["-e", "setInterval(() => {}, 1000)"], { stdio: "ignore" });
    const { child } = await start(ANSWERS.replace("STATUS", "200"));
    const folder = newFolder();
    const pids = (orchestratorPid: number, dashboardPid: number) =>
      write(folder, { ".pulse/.pid.json": JSON.stringify({ orchestratorPid, dashboardPid, startedAt: "" }) });

    pids(child.pid!, other.pid!); // the dashboard ended, and another program got its number
    assert.match((await pulse(["stop"], folder)).out, /terminated/);
    await sleep(500);
    assert.deepEqual([alive(child.pid!), alive(other.pid!)], [false, true]);
    assert.equal(existsSync(join(folder, ".pulse/.pid.json")), false);

    pids(other.pid!, other.pid!); // left over from before a restart of the computer
    assert.match((await pulse(["stop"], folder)).out, /not running/);
    assert.ok(alive(other.pid!));
    other.kill();
  });
});
