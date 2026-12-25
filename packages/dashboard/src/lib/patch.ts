export interface PatchLine {
  kind: "file" | "hunk" | "add" | "del" | "same";
  text: string;
}

/**
 * The lines of a unified diff to show. Its header is left out, but only the
 * header: a removed SQL comment "-- old" is the line "--- old" in a diff. The
 * second and later files of a patch start with a line that names them.
 */
export function patchLines(patch: string): PatchLine[] {
  const lines: PatchLine[] = [];
  let left = { old: 0, new: 0 }; // what is still to come of the current hunk
  let files = 0;
  for (const text of patch.trimEnd().split("\n")) {
    const inHunk = left.old > 0 || left.new > 0;
    const hunk = !inHunk && /^@@ -\d+(?:,(\d+))? \+\d+(?:,(\d+))? @@/.exec(text);
    if (hunk) {
      left = { old: Number(hunk[1] ?? 1), new: Number(hunk[2] ?? 1) };
      lines.push({ kind: "hunk", text });
    } else if (inHunk) {
      const kind = text.startsWith("+") ? "add" : text.startsWith("-") ? "del" : "same";
      if (kind !== "add" && !text.startsWith("\\")) left.old--;
      if (kind !== "del" && !text.startsWith("\\")) left.new--;
      lines.push({ kind, text });
    } else if (text.startsWith("+++ ") && files++ > 0) {
      lines.push({ kind: "file", text: text.replace(/^\+\+\+ (b\/)?/, "") });
    }
  }
  return lines;
}
