import type { Num } from "../api/types";

/** Parses a backend decimal (string or number) without losing it to NaN. */
export function toNumber(value: Num | null | undefined): number | null {
  if (value === null || value === undefined || value === "") return null;
  const n = typeof value === "number" ? value : Number(value);
  return Number.isFinite(n) ? n : null;
}

const inr = new Intl.NumberFormat("en-IN", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
const qtyFmt = new Intl.NumberFormat("en-IN", { maximumFractionDigits: 3 });

/** Money with Indian digit grouping (1,45,000.00), the format the source data uses. */
export function money(value: Num | null | undefined, currency?: string | null): string {
  const n = toNumber(value);
  if (n === null) return "—";
  return currency ? `${currency} ${inr.format(n)}` : inr.format(n);
}

export function qty(value: Num | null | undefined): string {
  const n = toNumber(value);
  return n === null ? "—" : qtyFmt.format(n);
}

export function ms(value: Num | null | undefined): string {
  const n = toNumber(value);
  if (n === null) return "—";
  if (n >= 1000) return `${(n / 1000).toFixed(n >= 10000 ? 0 : 1)} s`;
  return `${n < 10 ? n.toFixed(1) : Math.round(n)} ms`;
}

export function pct(value: number | null | undefined, digits = 1): string {
  return value === null || value === undefined ? "—" : `${value.toFixed(digits)}%`;
}

export function relativeTime(iso: string): string {
  const then = new Date(iso).getTime();
  const s = Math.round((Date.now() - then) / 1000);
  if (s < 60) return "just now";
  if (s < 3600) return `${Math.floor(s / 60)}m ago`;
  if (s < 86400) return `${Math.floor(s / 3600)}h ago`;
  return new Date(iso).toLocaleDateString("en-IN", { day: "numeric", month: "short" });
}

export function cellText(value: unknown): string {
  if (value === null || value === undefined) return "";
  return String(value);
}
