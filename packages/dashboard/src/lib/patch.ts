export interface PatchLine {
  kind: "file" | "hunk" | "add" | "del" | "same";
  text: string;
}

/**
 * The lines of a unified diff to show. Its header is left out, but only the
 * header: a removed SQL comment "-- old" is the line "--- old" in a diff. The
 * second and later files of a patch start with a line that names them. An AI
 * miscounts the lines of a hunk now and then: none is left out because of that.
 */
export function patchLines(patch: string): PatchLine[] {
  const all = patch.trimEnd().split("\n");
  const lines: PatchLine[] = [];
  let left = { old: 0, new: 0 }; // what is still to come of the current hunk, by its own count
  let header = true;
  let files = 0;
  all.forEach((text, i) => {
    const hunk = /^@@ -\d+(?:,(\d+))? \+\d+(?:,(\d+))? @@/.exec(text);
    if (hunk) {
      left = { old: Number(hunk[1] ?? 1), new: Number(hunk[2] ?? 1) };
      header = false;
      lines.push({ kind: "hunk", text });
      return;
    }
    const complete = left.old <= 0 && left.new <= 0;
    if (text.startsWith("diff --git ") || (complete && text.startsWith("--- ") && all[i + 1]?.startsWith("+++ "))) header = true;
    if (header) {
      if (text.startsWith("+++ ") && files++ > 0) lines.push({ kind: "file", text: text.replace(/^\+\+\+ (b\/)?/, "") });
      return;
    }
    const kind = text.startsWith("+") ? "add" : text.startsWith("-") ? "del" : "same";
    if (kind !== "add" && !text.startsWith("\\")) left.old--;
    if (kind !== "del" && !text.startsWith("\\")) left.new--;
    lines.push({ kind, text });
  });
  return lines.length ? lines : all.map((text) => ({ kind: "same", text }));
}
