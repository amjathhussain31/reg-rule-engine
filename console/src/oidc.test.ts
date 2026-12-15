import { expect, test } from "vitest";
import { authorizeParams, pkcePair } from "./oidc";

// RFC 7636 appendix B test vector
test("PKCE challenge matches the RFC 7636 example", async () => {
  const { challenge } = await pkcePair("dBjftJeZ4CVP-mB92K27uhbUJU1p1r_wW1gFWFOEjXk");
  expect(challenge).toBe("E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM");
});

test("sign-in always forces fresh authentication so the one-time-code step runs", () => {
  const q = authorizeParams("s", "c", "http://localhost:8000/");
  expect(q.get("prompt")).toBe("login");
  expect(q.get("code_challenge_method")).toBe("S256");
});
