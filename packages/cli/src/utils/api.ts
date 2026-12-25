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

/**
 * Sends JSON and waits for the answer, however long it takes: `fetch` gives up
 * after 5 minutes, and a review with repairs can take longer.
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
        try {
          resolve(JSON.parse(Buffer.concat(parts).toString("utf-8")) as T);
        } catch (err) {
          reject(err);
        }
      });
    });
    req.on("error", reject);
    req.end(data);
  });
}
