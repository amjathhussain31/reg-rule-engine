// Wording for the limits grid.
export function fieldLabel(f: string | null): string {
  return ({ "txn.amount": "Amount (INR)", "account.age_days": "Account age (days)" } as Record<string, string>)[f ?? ""] ?? "Value";
}
export function columnLabel(f: string | null): string {
  if (!f) return "All records";
  return f.replace("txn.", "").replace("customer.", "customer ").replace("_", " ");
}
/** "Alerts from 15001 up (not at 15000)" per column, from the cells; null when the answer never changes. */
export function flipSentence(rows: (string | null)[], cells: boolean[][], col: number, label: string): string | null {
  for (let i = 1; i < rows.length; i++) {
    if (cells[i][col] !== cells[i - 1][col]) {
      const to = cells[i][col] ? "starts to alert" : "stops alerting";
      return `${label}: ${to} at ${rows[i]} (was ${cells[i - 1][col] ? "alerting" : "not alerting"} at ${rows[i - 1]})`;
    }
  }
  return null;
}
