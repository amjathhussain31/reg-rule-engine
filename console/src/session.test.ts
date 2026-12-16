import { describe, expect, it } from "vitest";
import { msUntilRefresh, tokenExpiry, tokenUsername } from "./session";

const jwt = (payload: object) => "h." + btoa(JSON.stringify(payload)).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "") + ".s";

describe("session keep-alive timing", () => {
  it("reads exp and the display name from a token payload", () => {
    const t = jwt({ exp: 1_800_000_000, preferred_username: "approver1" });
    expect(tokenExpiry(t)).toBe(1_800_000_000_000);
    expect(tokenUsername(t)).toBe("approver1");
    expect(tokenExpiry("garbage")).toBeNull();
    expect(tokenUsername("garbage")).toBeNull();
  });
  it("renews one minute before the token ends, never in a tight loop, and by default every 4 minutes", () => {
    expect(msUntilRefresh(1_000_000 + 600_000, 1_000_000)).toBe(540_000);
    expect(msUntilRefresh(1_000_000 + 30_000, 1_000_000)).toBe(5_000);      // already inside the last minute
    expect(msUntilRefresh(null, 0)).toBe(240_000);
  });
});
