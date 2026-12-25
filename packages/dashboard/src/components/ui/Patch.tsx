import { patchLines, type PatchLine } from "../../lib/patch";
import ui from "./ui.module.css";
import styles from "./Patch.module.css";

const LOOK = { file: styles.fileHead, hunk: ui.codeHunk, add: ui.codeAdd, del: ui.codeDel, same: ui.codeLine };

/** A unified diff, or a plain file when `plain` is set. */
export function Patch({ text, file, plain = false }: { text: string; file: string; plain?: boolean }) {
  const lines: PatchLine[] = plain ? text.trimEnd().split("\n").map((line) => ({ kind: "same", text: line })) : patchLines(text);
  return (
    <div className={ui.code} role="region" aria-label={file} tabIndex={0}>
      <div className={styles.fileHead}>{file}</div>
      <div className={styles.lines}>
        {lines.map((line, i) => (
          <div key={i} className={LOOK[line.kind]}>
            {line.text || " "}
          </div>
        ))}
      </div>
    </div>
  );
}
