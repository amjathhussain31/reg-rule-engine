import { describe, expect, it } from "vitest";
import { columnLabel, flipSentence } from "./limits";

describe("limits grid wording", () => {
  it("says where the answer changes", () => {
    const rows = ["14999", "15000", "15001"];
    const cells = [[false, false], [false, false], [true, false]];
    expect(flipSentence(rows, cells, 0, "no AFA")).toBe("no AFA: starts to alert at 15001 (was not alerting at 15000)");
    expect(flipSentence(rows, cells, 1, "AFA")).toBeNull();
  });
  it("names the column field", () => {
    expect(columnLabel("txn.auth")).toBe("auth");
    expect(columnLabel(null)).toBe("All records");
  });
});
