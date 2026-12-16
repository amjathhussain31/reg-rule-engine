// A rule's `when` is one expression string. For the reviewer it is shown condition by condition, in plain words.

/** Split on top-level `&&` (not inside brackets or quotes). */
export function splitConditions(when: string): string[] {
  const out: string[] = [];
  let depth = 0, quote = "", cur = "";
  for (let i = 0; i < when.length; i++) {
    const ch = when[i];
    if (quote) { cur += ch; if (ch === quote) quote = ""; continue; }
    if (ch === "'" || ch === '"') { quote = ch; cur += ch; continue; }
    if (ch === "(" || ch === "[") depth++;
    if (ch === ")" || ch === "]") depth--;
    if (depth === 0 && ch === "&" && when[i + 1] === "&") { out.push(cur.trim()); cur = ""; i++; continue; }
    cur += ch;
  }
  if (cur.trim()) out.push(cur.trim());
  return out.map((c) => (c.startsWith("(") && c.endsWith(")") && balanced(c.slice(1, -1)) ? c.slice(1, -1).trim() : c));
}

function balanced(s: string): boolean {
  let d = 0;
  for (const ch of s) { if (ch === "(") d++; if (ch === ")") { d--; if (d < 0) return false; } }
  return d === 0;
}

/** Light plain-English wording; anything not recognised is shown as written. */
export function plain(cond: string): string {
  let t = cond.replace(/\btxn\./g, "").replace(/\bcustomer\./g, "customer ");
  t = t.replace(/is_null\(([^)]+)\)/g, "$1 is missing").replace(/\|\|/g, " or ").replace(/&&/g, " and ");
  t = t.replace(/ == /g, " equals ").replace(/ != /g, " is not ").replace(/ >= /g, " is at least ")
    .replace(/ <= /g, " is at most ").replace(/ > /g, " is greater than ").replace(/ < /g, " is less than ");
  return t.replace(/'/g, "");
}
