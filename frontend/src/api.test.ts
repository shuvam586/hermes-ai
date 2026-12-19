import { describe, expect, it, vi } from "vitest";
import { ApiError, isSpecError, waitUntilProcessed } from "./api";

describe("waitUntilProcessed", () => {
  it("polls until the row leaves QUEUED / PROCESSING", async () => {
    const statuses = ["QUEUED", "PROCESSING", "NEEDS_REVIEW"];
    const load = vi.fn(async () => ({ status: statuses.shift()! }));
    const row = await waitUntilProcessed(load, 1);
    expect(row.status).toBe("NEEDS_REVIEW");
    expect(load).toHaveBeenCalledTimes(3);
  });

  it("returns FAILED rows too, so the caller can show the error", async () => {
    const row = await waitUntilProcessed(async () => ({ status: "FAILED", error: "boom" }), 1);
    expect(row).toEqual({ status: "FAILED", error: "boom" });
  });

  it("gives up after the timeout", async () => {
    await expect(waitUntilProcessed(async () => ({ status: "QUEUED" }), 1, 5)).rejects.toThrow(/Still processing/);
  });
});

describe("isSpecError", () => {
  it("is true only for a 422, the server's answer to a mapping that can't run", () => {
    expect(isSpecError(new ApiError(422, "This mapping can't run: 'sku' ..."))).toBe(true);
    expect(isSpecError(new ApiError(500, "boom"))).toBe(false);
    expect(isSpecError(new Error("network"))).toBe(false);
    expect(isSpecError(null)).toBe(false);
  });
});
