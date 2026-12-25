import { useEffect, useState } from "react";
import { getOrchestratorUrl } from "./config";

/** Whether git has the hook that starts Pulse before a push. The setting alone does nothing. null: not known. */
export function usePushHook(isConnected: boolean): boolean | null {
  const [installed, setInstalled] = useState<boolean | null>(null);
  useEffect(() => {
    if (!isConnected) return;
    fetch(`${getOrchestratorUrl()}/api/push-hook`)
      .then((res) => res.json())
      .then((data) => setInstalled(data.installed ?? null))
      .catch(() => setInstalled(null));
  }, [isConnected]);
  return installed;
}
