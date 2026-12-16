import { describe, expect, it } from "vitest";
import { plain, splitConditions } from "./conditions";

describe("rule conditions", () => {
  it("splits on top-level && only", () => {
    expect(splitConditions("txn.mandate == 'recurring' && txn.amount > 15000 && (is_null(txn.auth) || txn.auth != 'afa')"))
      .toEqual(["txn.mandate == 'recurring'", "txn.amount > 15000", "is_null(txn.auth) || txn.auth != 'afa'"]);
    expect(splitConditions("a == 'x && y'")).toEqual(["a == 'x && y'"]);
    expect(splitConditions("(a > 1 && b > 2)")).toEqual(["a > 1 && b > 2"]);   // one parenthesised group stays whole after unwrapping
  });
  it("words a condition in plain language", () => {
    expect(plain("txn.amount > 15000")).toBe("amount is greater than 15000");
    expect(plain("is_null(txn.auth) || txn.auth != 'afa'")).toBe("auth is missing  or  auth is not afa");
  });
});
