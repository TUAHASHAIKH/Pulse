/**
 * Pulse CLI — JSON Files in .pulse/
 */

import { readFile } from "node:fs/promises";

/** The object in a file, or null when there is none that can be used. */
export async function readJson(path: string): Promise<Record<string, unknown> | null> {
  try {
    const data = JSON.parse((await readFile(path, "utf-8")).replace(/^\uFEFF/, "")); // Notepad may add a mark
    return data && typeof data === "object" && !Array.isArray(data) ? data : null;
  } catch {
    return null;
  }
}
