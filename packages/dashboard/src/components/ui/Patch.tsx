import ui from "./ui.module.css";
import styles from "./Patch.module.css";

/** A unified diff, or a plain file when `plain` is set. */
export function Patch({ text, file, plain = false }: { text: string; file: string; plain?: boolean }) {
  const lines = text.trimEnd().split("\n");
  const body = plain ? lines : lines.filter((l) => !/^(--- |\+\+\+ |diff --git)/.test(l));
  const look = (l: string) =>
    plain ? ui.codeLine : l.startsWith("@@") ? ui.codeHunk : l.startsWith("+") ? ui.codeAdd : l.startsWith("-") ? ui.codeDel : ui.codeLine;
  return (
    <div className={ui.code} role="region" aria-label={file} tabIndex={0}>
      <div className={styles.fileHead}>{file}</div>
      <div className={styles.lines}>
        {body.map((l, i) => (
          <div key={i} className={look(l)}>
            {l || " "}
          </div>
        ))}
      </div>
    </div>
  );
}
