import { describe, expect, it } from "vitest";
import { STEPS, stepStates } from "./pipeline";

describe("pipeline strip", () => {
  it("has ten steps and a human at upload and approval", () => {
    expect(STEPS).toHaveLength(10);
    expect(STEPS.filter((s) => s.actor === "HUMAN").map((s) => s.name)).toEqual(["Upload", "Approval"]);
  });
  it("a case waiting for approval has eight steps done and the approval step waiting for a person", () => {
    const s = stepStates("PendingApproval");
    expect(s.slice(0, 8).every((x) => x === "done")).toBe(true);
    expect(s[8]).toBe("waiting");
    expect(s[9]).toBe("pending");
  });
  it("an approved case is complete, a not-applicable case stops after intake", () => {
    expect(stepStates("Approved").every((x) => x === "done")).toBe(true);
    const n = stepStates("NotApplicable");
    expect(n[2]).toBe("stopped");
    expect(n[0]).toBe("done");
  });
});
