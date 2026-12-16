import { describe, expect, it } from "vitest";
import { barWidth, deploymentLabel, pct, shortHash } from "./format";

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

describe("deploymentLabel", () => {
  it("says what happened to the rule after approval", () => {
    expect(deploymentLabel(null, true)).toBe("not deployed");
    expect(deploymentLabel(null, false)).toBeNull();
    expect(deploymentLabel({ state: "running", stage: "canary-10" }, true)).toBe("rolling out at canary-10");
    expect(deploymentLabel({ state: "completed", stage: "live" }, true)).toBe("live");
    expect(deploymentLabel({ state: "rolled_back", stage: "canary-10" }, true)).toBe("rolled back at canary-10");
    expect(deploymentLabel({ state: "halted", stage: "canary-1" }, true)).toBe("halted at canary-1");
    expect(deploymentLabel({ state: "abandoned" }, true)).toBe("abandoned");
  });
});
