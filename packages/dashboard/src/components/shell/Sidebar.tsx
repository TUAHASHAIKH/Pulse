"use client";

import { useSyncExternalStore, type ReactNode } from "react";
import { Activity, LayoutGrid, Moon, Settings, ShieldAlert, Siren, Sun, Wrench } from "lucide-react";
import { getOrchestratorHost } from "../../lib/config";
import { useTheme } from "../../lib/theme";
import ui from "../ui/ui.module.css";
import styles from "./Sidebar.module.css";

export type ViewId = "overview" | "live" | "findings" | "repairs" | "incidents" | "settings";

const ITEMS: { id: ViewId; label: string; icon: ReactNode }[] = [
  { id: "overview", label: "Overview", icon: <LayoutGrid size={18} aria-hidden /> },
  { id: "live", label: "Live run", icon: <Activity size={18} aria-hidden /> },
  { id: "findings", label: "Findings", icon: <ShieldAlert size={18} aria-hidden /> },
  { id: "repairs", label: "Repairs", icon: <Wrench size={18} aria-hidden /> },
  { id: "incidents", label: "Incidents", icon: <Siren size={18} aria-hidden /> },
  { id: "settings", label: "Settings", icon: <Settings size={18} aria-hidden /> },
];

const noSubscribe = () => () => {};

export function Sidebar({
  active,
  onSelect,
  isConnected,
  isReviewActive,
  findingsCount,
}: {
  active: ViewId;
  onSelect: (id: ViewId) => void;
  isConnected: boolean;
  isReviewActive: boolean;
  findingsCount: number;
}) {
  const { theme, toggle } = useTheme();
  // Read on the client: the server render can't see ?api= or saved settings
  const host = useSyncExternalStore(noSubscribe, getOrchestratorHost, () => "");

  return (
    <nav className={styles.sidebar} aria-label="Main">
      <div className={styles.brand}>
        <svg width="26" height="26" viewBox="0 0 24 24" fill="none" stroke="var(--accent)" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
          <path d="M3 12h4l3-8 4 16 3-8h4" />
        </svg>
        <span className={styles.brandName}>Pulse</span>
      </div>

      {ITEMS.map((item) => {
        const isActive = item.id === active;
        return (
          <button
            key={item.id}
            type="button"
            className={isActive ? styles.itemActive : styles.item}
            aria-current={isActive ? "page" : undefined}
            onClick={() => onSelect(item.id)}
          >
            {item.icon}
            {item.label}
            {item.id === "live" && isReviewActive && <span className={ui.live} style={{ marginLeft: "auto" }} aria-label="Review running" />}
            {item.id === "findings" && findingsCount > 0 && <span className={styles.badge}>{findingsCount}</span>}
          </button>
        );
      })}

      <div className={styles.footer}>
        <div className={styles.status} role="status">
          <div className={styles.statusRow}>
            <span className={ui.dot} style={{ background: isConnected ? "var(--ok)" : "var(--crit)" }} />
            {isConnected ? "Orchestrator online" : "Orchestrator offline"}
          </div>
          <div className={styles.host}>{host}</div>
        </div>
        <button type="button" className={styles.themeToggle} onClick={toggle} aria-label={`Switch to ${theme === "dark" ? "light" : "dark"} theme`}>
          {theme === "dark" ? <Sun size={16} aria-hidden /> : <Moon size={16} aria-hidden />}
          {theme === "dark" ? "Light theme" : "Dark theme"}
        </button>
      </div>
    </nav>
  );
}
