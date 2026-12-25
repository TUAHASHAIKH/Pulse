/**
 * Pulse CLI — Requests to the Orchestrator
 */

import { request } from "node:http";

export type Severity = "critical" | "warning" | "info";

export interface Finding {
  file: string;
  line: number;
  severity: Severity;
  category: string;
  title: string;
  explanation: string;
  suggested_fix?: string;
  confidence?: number;
  evidence?: string;
  source?: string;
  rule_id?: string | null;
}

export interface AgentResult {
  agent_name: string;
  error?: string | null;
  findings: Finding[];
}

export interface Review {
  status: string;
  review_id?: string;
  message?: string;
  posted_comment?: boolean;
  results?: AgentResult[];
  repair_results?: Array<{ status: string }>;
  scan_stats?: {
    files_total: number;
    files_to_scan: number;
    files_skipped: number;
    files_oversized: number;
    files_unfinished?: number;
  };
}

/** Not "localhost": that can mean ::1 first, where Pulse doesn't listen. */
export const apiUrl = (port: number) => `http://127.0.0.1:${port}`;

/** What the orchestrator says about itself, or null when none answers there. */
export async function health(port: number): Promise<{ uptime_seconds: number } | null> {
  try {
    const res = await fetch(`${apiUrl(port)}/health`, { signal: AbortSignal.timeout(10_000) });
    return res.ok ? await res.json() as { uptime_seconds: number } : null;
  } catch {
    return null;
  }
}

/** The reason in an answer that is an error. FastAPI puts it in `detail`: a text, or a list of wrong fields. */
function reason(status: number, text: string): string {
  let detail: unknown = text;
  try {
    detail = JSON.parse(text).detail;
  } catch {
    // not JSON: the text itself
  }
  if (Array.isArray(detail)) detail = detail.map((field) => field?.msg).join("; ");
  return `Pulse answered with HTTP ${status}${detail ? `: ${String(detail).slice(0, 300)}` : ""}`;
}

/**
 * Sends JSON and waits for the answer, however long it takes: `fetch` gives up
 * after 5 minutes, and a review with repairs can take longer. Any answer but a
 * good one is an error, so it can't be mistaken for a review without findings.
 */
export function postJson<T>(url: string, body: unknown): Promise<T> {
  const data = JSON.stringify(body);
  return new Promise((resolve, reject) => {
    const req = request(url, {
      method: "POST",
      headers: { "Content-Type": "application/json", "Content-Length": Buffer.byteLength(data) },
    }, (res) => {
      const parts: Buffer[] = [];
      res.on("data", (part: Buffer) => parts.push(part));
      res.on("error", reject);
      res.on("end", () => {
        const text = Buffer.concat(parts).toString("utf-8");
        const status = res.statusCode ?? 0;
        try {
          if (status < 200 || status >= 300) throw new Error(reason(status, text));
          resolve(JSON.parse(text) as T);
        } catch (err) {
          reject(err);
        }
      });
    });
    req.on("error", reject);
    req.end(data);
  });
}
