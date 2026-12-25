/** What the copy buttons of a finding put on the clipboard. */

/** A suggested fix can be a diff or plain code. A list in YAML also has lines that start with "-". */
export const isDiff = (fix: string) => /^(@@ |\+(?!\+))/m.test(fix);

/** The code after the fix. */
export function newSide(fix: string): string {
  if (!isDiff(fix)) return fix;
  return fix.split("\n").filter((l) => !/^(-|@@ |\+\+\+ )/.test(l)).map((l) => l.replace(/^\+/, "")).join("\n");
}

const COMMENTS: [start: string, end: string, files: string[]][] = [
  ["# ", "", ["py", "rb", "sh", "yaml", "yml", "toml", "r", "pl", "ps1", "dockerfile", "env", "tf", "ex", "exs", "makefile"]],
  ["-- ", "", ["sql", "lua", "hs"]],
  ["<!-- ", " -->", ["html", "htm", "xml", "vue", "svelte", "md", "svg"]],
  ["/* ", " */", ["css"]],
];

/** A comment that tells Pulse to leave this line alone, in the syntax of the file. */
export function ignoreComment(file: string, category: string): string {
  const kind = file.split("/").pop()!.split(".").pop()!.toLowerCase(); // "Dockerfile" is its own kind
  const [start, end] = COMMENTS.find(([, , files]) => files.includes(kind)) ?? ["// ", ""];
  return `${start}pulse-ignore[${category}]${end}`;
}
