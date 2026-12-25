import { getOrchestratorUrl } from "./config";

export interface Answer<T> {
  ok: boolean;
  /** what the orchestrator said, or in plain words what went wrong */
  message: string;
  data: T | null;
}

/** Asks the orchestrator to do something. Never throws. */
export async function send<T = Record<string, unknown>>(method: "POST" | "DELETE", path: string, body?: object): Promise<Answer<T>> {
  let res: Response;
  try {
    res = await fetch(`${getOrchestratorUrl()}${path}`, {
      method,
      ...(body && { headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) }),
    });
  } catch {
    return { ok: false, message: "Could not reach Pulse. Is `pulse start` still running?", data: null };
  }
  const data = await res.json().catch(() => null);
  const ok = res.ok && data !== null && data.success !== false && data.status !== "error";
  const said = data?.message ?? data?.detail; // FastAPI puts its own errors in `detail`: a text, or a list
  return { ok, message: typeof said === "string" && said ? said : ok ? "" : `Pulse could not do this (HTTP ${res.status}).`, data };
}
