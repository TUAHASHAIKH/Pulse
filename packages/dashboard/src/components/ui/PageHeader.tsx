import type { ReactNode } from "react";
import ui from "./ui.module.css";

export function PageHeader({
  crumb,
  title,
  children,
  meta,
}: {
  crumb?: ReactNode;
  title: ReactNode;
  /** Buttons on the right */
  children?: ReactNode;
  /** A line of small facts under the title */
  meta?: ReactNode;
}) {
  return (
    <header className={ui.header}>
      <div className={ui.headerText}>
        {crumb && <div className={ui.crumb}>{crumb}</div>}
        <h1 className={ui.title}>{title}</h1>
        {meta && <div className={ui.muted} style={{ display: "flex", flexWrap: "wrap", gap: 16, fontSize: 13 }}>{meta}</div>}
      </div>
      {children && <div className={ui.headerActions}>{children}</div>}
    </header>
  );
}

export function EmptyState({ icon, title, children }: { icon?: ReactNode; title: string; children?: ReactNode }) {
  return (
    <div className={ui.empty}>
      {icon}
      <div className={ui.emptyTitle}>{title}</div>
      {children && <div style={{ maxWidth: 420 }}>{children}</div>}
    </div>
  );
}
