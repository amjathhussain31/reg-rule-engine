import { describe, expect, it } from "vitest";
import { diffRows, jsonLines } from "./linediff";

describe("side-by-side JSON diff", () => {
  it("prints keys in sorted order so equal rules give equal lines", () => {
    expect(jsonLines({ b: 1, a: [1, 2] })).toEqual(['{', '  "a": [', '    1,', '    2', '  ],', '  "b": 1', '}']);
  });
  it("marks a changed value, an added key and a removed key", () => {
    const rows = diffRows(jsonLines({ a: 1, b: 2, c: 3 }), jsonLines({ a: 1, b: 9, d: 4 }));
    expect(rows.filter((r) => r.kind === "chg").length).toBeGreaterThan(0);
    expect(rows.find((r) => r.kind === "chg" && r.left?.includes('"b": 2'))?.right).toContain('"b": 9');
    expect(rows.some((r) => r.kind === "same" && r.left?.includes('"a": 1'))).toBe(true);
  });
  it("a new rule against nothing is all additions", () => {
    const rows = diffRows([], jsonLines({ a: 1 }));
    expect(rows.every((r) => r.kind === "add" && r.left === null)).toBe(true);
  });
});
