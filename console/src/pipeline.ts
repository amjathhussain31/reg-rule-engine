// The pipeline strip: ten steps, each owned by a person (HUMAN), deterministic code (CODE) or a model (AI).
export type Actor = "HUMAN" | "CODE" | "AI";
export const STEPS: { name: string; actor: Actor }[] = [
  { name: "Upload", actor: "HUMAN" }, { name: "Intake", actor: "CODE" }, { name: "Extract", actor: "AI" },
  { name: "Map", actor: "AI" }, { name: "Author", actor: "AI" }, { name: "Validate", actor: "CODE" },
  { name: "Backtest", actor: "CODE" }, { name: "Impact", actor: "CODE" }, { name: "Approval", actor: "HUMAN" },
  { name: "Audit", actor: "CODE" },
];
export type StepState = "done" | "running" | "waiting" | "pending" | "stopped";

// stages after which nothing runs by itself any more (a person acts, or the case ended)
export const SETTLED = new Set(["PendingApproval", "Approved", "Rejected", "NotApplicable", "NoRuleDrafted", "NoObligations", "Failed"]);

// how many steps are finished at each case stage (workflow stage names)
const DONE: Record<string, number> = {
  Submitted: 1, ApplicabilityChecked: 2, NoObligations: 3, ObligationsExtracted: 3, Mapped: 4, NoRuleDrafted: 4,
  Validated: 6, Backtested: 8, PendingApproval: 8, Approved: 10, Rejected: 10,
};

export function stepStates(stage: string | undefined): StepState[] {
  if (stage === "NotApplicable") return STEPS.map((_, i) => (i < 2 ? "done" : i === 9 ? "done" : "stopped"));
  const done = stage && stage in DONE ? DONE[stage] : 1;
  return STEPS.map((_, i) => {
    if (i < done) return "done";
    if (i === done) return stage === "PendingApproval" ? "waiting" : stage && SETTLED.has(stage) ? "pending" : "running";
    return "pending";
  });
}

// the console tab that shows what each step produced
export const STEP_TAB: (string | null)[] = [null, "Evidence", "Obligations", "Obligations", "Difference", "Evidence", "Impact", "Impact", "Decision", "Audit"];
