// Pure helpers (unit-tested). Money and rates are decimal STRINGS from the API: never converted to float for storage.
export function pct(rate: string): string {
  // "0.0123" -> "1.23%" by decimal string shift, no float arithmetic (truncates beyond 2 places)
  const m = /^(-?)(\d+)(?:\.(\d+))?$/.exec(rate.trim());
  if (!m) return rate;
  const [, sign, whole, frac = ""] = m;
  const f = frac.padEnd(2, "0");
  return `${sign}${(BigInt(whole) * 100n + BigInt(f.slice(0, 2))).toString()}.${f.slice(2, 4).padEnd(2, "0")}%`;
}

export function barWidth(part: number, whole: number): number {
  if (whole <= 0 || part <= 0) return 0;
  return Math.min(100, Math.max(1, Math.round((part * 100) / whole)));
}

export function shortHash(h: string): string {
  return h.length > 18 ? h.slice(0, 14) + "…" + h.slice(-4) : h;
}
