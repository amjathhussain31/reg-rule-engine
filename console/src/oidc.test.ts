import { expect, test } from "vitest";
import { pkcePair } from "./oidc";

// RFC 7636 appendix B test vector
test("PKCE challenge matches the RFC 7636 example", async () => {
  const { challenge } = await pkcePair("dBjftJeZ4CVP-mB92K27uhbUJU1p1r_wW1gFWFOEjXk");
  expect(challenge).toBe("E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM");
});
