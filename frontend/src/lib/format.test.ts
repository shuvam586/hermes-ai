import { afterEach, describe, expect, it, vi } from "vitest";
import { cellText, money, ms, pct, qty, relativeTime, toNumber } from "./format";

describe("toNumber", () => {
  it("returns null for absent values", () => {
    expect(toNumber(null)).toBeNull();
    expect(toNumber(undefined)).toBeNull();
    expect(toNumber("")).toBeNull();
  });

  it("parses numbers and numeric strings", () => {
    expect(toNumber(7)).toBe(7);
    expect(toNumber("12.5")).toBe(12.5);
    expect(toNumber("-3")).toBe(-3);
  });

  it("returns null instead of NaN/Infinity for junk", () => {
    expect(toNumber("abc")).toBeNull();
    expect(toNumber("1,000")).toBeNull();
    expect(toNumber(Number.POSITIVE_INFINITY)).toBeNull();
    expect(toNumber(Number.NaN)).toBeNull();
  });
});

describe("money / qty", () => {
  it("formats money with Indian digit grouping", () => {
    expect(money(145000)).toBe("1,45,000.00");
    expect(money("9200")).toBe("9,200.00");
    expect(money(0)).toBe("0.00");
  });

  it("prefixes the currency when given and shows a dash for nulls", () => {
    expect(money("9200", "INR")).toBe("INR 9,200.00");
    expect(money(null)).toBe("—");
    expect(money(undefined, "INR")).toBe("—");
  });

  it("formats quantities without forced decimals", () => {
    expect(qty("1500.5")).toBe("1,500.5");
    expect(qty(3)).toBe("3");
    expect(qty(null)).toBe("—");
  });
});

describe("ms", () => {
  it("shows sub-second values as milliseconds", () => {
    expect(ms(5)).toBe("5.0 ms");
    expect(ms(19)).toBe("19 ms");
    expect(ms(999)).toBe("999 ms");
  });

  it("shows second-scale values as seconds", () => {
    expect(ms(1000)).toBe("1.0 s");
    expect(ms(1500)).toBe("1.5 s");
    expect(ms(12000)).toBe("12 s");
  });

  it("shows a dash for nulls", () => {
    expect(ms(null)).toBe("—");
  });
});

describe("pct", () => {
  it("formats with one decimal by default", () => {
    expect(pct(59.09)).toBe("59.1%");
    expect(pct(100)).toBe("100.0%");
  });

  it("honours a custom digit count and nulls", () => {
    expect(pct(59.09, 0)).toBe("59%");
    expect(pct(null)).toBe("—");
    expect(pct(undefined)).toBe("—");
  });
});

describe("relativeTime", () => {
  afterEach(() => {
    vi.useRealTimers();
  });

  it("buckets recent timestamps", () => {
    vi.useFakeTimers();
    vi.setSystemTime(new Date("2026-12-13T12:00:00Z"));
    const now = Date.now();
    expect(relativeTime(new Date(now).toISOString())).toBe("just now");
    expect(relativeTime(new Date(now - 5 * 60_000).toISOString())).toBe("5m ago");
    expect(relativeTime(new Date(now - 2 * 3_600_000).toISOString())).toBe("2h ago");
  });

  it("falls back to a short date for older timestamps", () => {
    vi.useFakeTimers();
    vi.setSystemTime(new Date("2026-12-13T12:00:00Z"));
    expect(relativeTime("2026-12-10T12:00:00Z")).toBe("10 Dec");
  });
});

describe("cellText", () => {
  it("stringifies values and blanks nullish ones", () => {
    expect(cellText(null)).toBe("");
    expect(cellText(undefined)).toBe("");
    expect(cellText(0)).toBe("0");
    expect(cellText(false)).toBe("false");
    expect(cellText("PO-1")).toBe("PO-1");
  });
});
