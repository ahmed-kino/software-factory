export function ago(iso: string | null | undefined): string {
  if (!iso) return "—";
  // The API returns naive UTC timestamps from SQLite; treat a missing offset as UTC.
  const hasZone = /[zZ]|[+-]\d\d:?\d\d$/.test(iso);
  const t = new Date(hasZone ? iso : `${iso}Z`).getTime();
  const s = Math.max(0, Math.round((Date.now() - t) / 1000));
  if (s < 60) return `${s}s ago`;
  if (s < 3600) return `${Math.floor(s / 60)}m ago`;
  if (s < 86400) return `${Math.floor(s / 3600)}h ago`;
  return `${Math.floor(s / 86400)}d ago`;
}

export function duration(start: string, end: string | null): string {
  const norm = (x: string) => (/[zZ]|[+-]\d\d:?\d\d$/.test(x) ? x : `${x}Z`);
  const ms = (end ? new Date(norm(end)).getTime() : Date.now()) - new Date(norm(start)).getTime();
  const s = Math.max(0, Math.round(ms / 1000));
  return s < 60 ? `${s}s` : `${Math.floor(s / 60)}m ${s % 60}s`;
}

export function usd(n: number | null | undefined): string {
  return `$${(n ?? 0).toFixed(2)}`;
}

export function label(state: string): string {
  return state.replace(/_/g, " ");
}
