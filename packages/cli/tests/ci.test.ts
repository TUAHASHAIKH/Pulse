import assert from "node:assert/strict";
import { describe, test } from "node:test";
import { toSarif } from "../src/commands/ci.js";
import { finding } from "./helpers.js";

describe("the report for GitHub's code scanning", () => {
  test("any file name is a valid address", () => {
    const found = ["app/[id]/my page.tsx", "src\\100%\\c#.py"].map((file) => ({ ...finding({ file }), agent: "quality" }));
    const { runs } = toSarif(found as never) as any;
    assert.deepEqual(runs[0].results.map((result: any) => result.locations[0].physicalLocation.artifactLocation.uri),
      ["app/%5Bid%5D/my%20page.tsx", "src/100%25/c%23.py"]);
  });
});
