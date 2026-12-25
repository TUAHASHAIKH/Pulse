import { History } from "lucide-react";
import type { usePulseSocket } from "../../lib/socket";
import ui from "./ui.module.css";

/** For a page without a review, e.g. after a reload: the last one is saved, so looking at it again costs nothing. */
export function OpenLastReview({ pulse, onOpen }: { pulse: ReturnType<typeof usePulseSocket>; onOpen: (reviewId: string) => void }) {
  const last = pulse.reviewHistory.find((r) => r.saved && r.status !== "cancelled");
  if (pulse.currentReview || !last) return null;
  return (
    <button type="button" className={ui.btn} style={{ marginTop: 14 }} onClick={() => onOpen(last.reviewId)}>
      <History size={16} aria-hidden /> Open the last review
    </button>
  );
}
