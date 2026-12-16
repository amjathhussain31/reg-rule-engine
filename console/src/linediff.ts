// Side-by-side line diff of two JSON documents (old on the left, new on the right).
export type Row = { left: string | null; right: string | null; kind: "same" | "del" | "add" | "chg" };

function sortedStringify(v: unknown, indent = 0): string[] {
  const pad = "  ".repeat(indent);
  if (Array.isArray(v)) {
    if (v.length === 0) return [pad + "[]"];
    const out = [pad + "["];
    v.forEach((x, i) => { const l = sortedStringify(x, indent + 1); l[l.length - 1] += i < v.length - 1 ? "," : ""; out.push(...l); });
    return [...out, pad + "]"];
  }
  if (v && typeof v === "object") {
    const keys = Object.keys(v as object).sort();
    if (keys.length === 0) return [pad + "{}"];
    const out = [pad + "{"];
    keys.forEach((k, i) => {
      const l = sortedStringify((v as Record<string, unknown>)[k], indent + 1);
      l[0] = "  ".repeat(indent + 1) + JSON.stringify(k) + ": " + l[0].trimStart();
      l[l.length - 1] += i < keys.length - 1 ? "," : "";
      out.push(...l);
    });
    return [...out, pad + "}"];
  }
  return [pad + JSON.stringify(v)];
}

export const jsonLines = (v: unknown) => sortedStringify(v);

export function diffRows(a: string[], b: string[]): Row[] {
  const n = a.length, m = b.length;
  const lcs: number[][] = Array.from({ length: n + 1 }, () => new Array(m + 1).fill(0));
  for (let i = n - 1; i >= 0; i--) for (let j = m - 1; j >= 0; j--)
    lcs[i][j] = a[i] === b[j] ? lcs[i + 1][j + 1] + 1 : Math.max(lcs[i + 1][j], lcs[i][j + 1]);
  const rows: Row[] = [];
  let i = 0, j = 0;
  while (i < n || j < m) {
    if (i < n && j < m && a[i] === b[j]) { rows.push({ left: a[i], right: b[j], kind: "same" }); i++; j++; }
    else if (i < n && (j === m || lcs[i + 1][j] >= lcs[i][j + 1])) { rows.push({ left: a[i++], right: null, kind: "del" }); }
    else { rows.push({ left: null, right: b[j++], kind: "add" }); }
  }
  // a run of removed lines followed by a run of added lines: pair them in order as changed lines
  const out: Row[] = [];
  for (let k = 0; k < rows.length; ) {
    if (rows[k].kind === "same") { out.push(rows[k++]); continue; }
    const dels: Row[] = [], adds: Row[] = [];
    while (k < rows.length && rows[k].kind === "del") dels.push(rows[k++]);
    while (k < rows.length && rows[k].kind === "add") adds.push(rows[k++]);
    const pairs = Math.min(dels.length, adds.length);
    for (let q = 0; q < pairs; q++) out.push({ left: dels[q].left, right: adds[q].right, kind: "chg" });
    out.push(...dels.slice(pairs), ...adds.slice(pairs));
  }
  return out;
}
