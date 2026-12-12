import { describe, expect, it } from "vitest";
import { barWidth, pct, shortHash } from "./format";

describe("format", () => {
  it("shows decimal strings as percentages without float maths", () => {
    expect(pct("0.0123")).toBe("1.23%");
    expect(pct("0.5")).toBe("50.00%");
    expect(pct("1")).toBe("100.00%");
    expect(pct("-0.0200")).toBe("-2.00%");
    expect(pct("n/a")).toBe("n/a");
  });
  it("bar widths stay in 1..100 and zero stays zero", () => {
    expect(barWidth(0, 10)).toBe(0);
    expect(barWidth(1, 1000)).toBe(1);
    expect(barWidth(50, 100)).toBe(50);
    expect(barWidth(500, 100)).toBe(100);
    expect(barWidth(5, 0)).toBe(0);
  });
  it("shortens hashes", () => {
    expect(shortHash("sha256:" + "a".repeat(64))).toMatch(/^sha256:aaaaaaa…aaaa$/);
    expect(shortHash("abc")).toBe("abc");
  });
});
