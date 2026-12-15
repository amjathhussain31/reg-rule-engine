// P8 gate: a reviewer completes a case end to end in the browser. Usage: node gate.mjs <base-url> <approver-token> <requester-token>
import { createRequire } from "node:module";
const require = createRequire(import.meta.url);
const { chromium } = require("playwright");
const [base, approver, requester] = process.argv.slice(2);
const fail = (m) => { console.error("GATE FAIL:", m); process.exitCode = 1; };
const browser = await chromium.launch();
const page = await browser.newPage();
const errors = [];
page.on("pageerror", (e) => errors.push(String(e)));
const signIn = async (tok) => {
  await page.goto(base + "/?dev=1");
  await page.getByLabel("Bearer token").fill(tok);
  await page.getByRole("button", { name: "Use token" }).click();
};
try {
  // 1. the requester can see the case but the server refuses their decision (maker-checker)
  await signIn(requester);
  await page.getByRole("button", { name: "Open case-1" }).click();
  await page.getByRole("tab", { name: "Decision" }).click();
  await page.getByRole("button", { name: "Approve" }).click();
  await page.getByRole("status").waitFor();
  if (!/maker-checker|forbidden|needs one of/i.test(await page.getByRole("status").innerText())) fail("requester was not refused");
  await page.getByRole("button", { name: "Sign out" }).click();

  // 2. the approver reviews every tab and approves
  await signIn(approver);
  await page.getByRole("button", { name: "Open case-1" }).click();
  if ((await page.getByTestId("stage").innerText()) !== "PendingApproval") fail("case not pending");
  for (const [tab, text] of [["Evidence", "Evidence pack"], ["Lineage", "Lineage"], ["Impact", "Backtest impact"],
                             ["Diff", "Diff"], ["Obligations", "Obligations (14)"], ["Rollout", "Rollout"], ["Audit", "auditor"]]) {
    await page.getByRole("tab", { name: tab }).click();
    await page.getByText(text, { exact: false }).first().waitFor({ timeout: 5000 });
  }
  await page.getByRole("tab", { name: "Decision" }).click();
  await page.getByLabel("Comment").fill("reviewed in the console");
  await page.getByRole("button", { name: "Approve" }).click();
  await page.getByText(/Recorded: approve/).waitFor({ timeout: 5000 });
  await page.getByTestId("stage").getByText("Approved").waitFor({ timeout: 5000 });
  const body = await page.locator("main").innerText();
  if (/eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}/.test(body)) fail("a signed token is visible in the page");

  // 3. halt and resume controls
  await page.getByRole("tab", { name: "Rollout" }).click();
  await page.getByRole("button", { name: "Halt", exact: true }).click();
  await page.getByRole("button", { name: "Halt", exact: true }).waitFor();
  if (errors.length) fail("page errors: " + errors.join("; "));
} catch (e) { fail(String(e)); }
await browser.close();
if (!process.exitCode) console.log("GATE OK");
