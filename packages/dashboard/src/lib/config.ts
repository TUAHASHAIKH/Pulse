/**
 * Where the dashboard finds the orchestrator.
 *
 *   1. NEXT_PUBLIC_ORCHESTRATOR_URL at build time
 *   2. `?api=<port>` or `?api=<url>` in the page URL (the CLI adds this when the
 *      orchestrator isn't on 8000); remembered in localStorage
 *   3. the dashboard's own host on port 8000
 */

const STORAGE_KEY = "pulse.orchestratorUrl";
const DEFAULT_PORT = "8000";

let cached: string | null = null;

export function getOrchestratorUrl(): string {
  if (cached) return cached;

  const fromEnv = process.env.NEXT_PUBLIC_ORCHESTRATOR_URL;
  if (fromEnv) return (cached = fromEnv.replace(/\/+$/, ""));

  if (typeof window === "undefined") return `http://localhost:${DEFAULT_PORT}`;

  const { protocol, hostname, search } = window.location;
  const param = new URLSearchParams(search).get("api");
  if (param) {
    const url = /^\d+$/.test(param) ? `${protocol}//${hostname}:${param}` : param.replace(/\/+$/, "");
    if (/^https?:\/\/[^\s/]+$/.test(url)) {
      try { window.localStorage.setItem(STORAGE_KEY, url); } catch { /* private mode */ }
      return (cached = url);
    }
  }

  try {
    const stored = window.localStorage.getItem(STORAGE_KEY);
    if (stored) return (cached = stored);
  } catch { /* private mode */ }

  return (cached = `${protocol}//${hostname}:${DEFAULT_PORT}`);
}

/** host:port for display */
export function getOrchestratorHost(): string {
  return getOrchestratorUrl().replace(/^https?:\/\//, "");
}
