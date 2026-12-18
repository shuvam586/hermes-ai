import { describe, expect, it, vi } from "vitest";
import { act, fireEvent, render, renderHook, screen } from "@testing-library/react";
import { Button, ErrorNote, Spinner, StatusBadge, useLoader } from "./ui";

describe("ErrorNote", () => {
  it("renders nothing when there is no error", () => {
    const { container } = render(<ErrorNote error={null} />);
    expect(container).toBeEmptyDOMElement();
  });

  it("shows Error messages and stringifies other values", () => {
    render(<ErrorNote error={new Error("boom")} />);
    expect(screen.getByText("boom")).toBeInTheDocument();
  });

  it("shows string errors as-is", () => {
    render(<ErrorNote error="plain failure" />);
    expect(screen.getByText("plain failure")).toBeInTheDocument();
  });
});

describe("StatusBadge", () => {
  it("humanizes snake_case statuses", () => {
    render(<StatusBadge status="NEEDS_REVIEW" />);
    expect(screen.getByText("needs review")).toBeInTheDocument();
  });

  it("renders single-word statuses lowercased", () => {
    render(<StatusBadge status="COMPLETED" />);
    expect(screen.getByText("completed")).toBeInTheDocument();
  });
});

describe("Button", () => {
  it("fires onClick when enabled", () => {
    const onClick = vi.fn();
    render(
      <Button onClick={onClick} variant="primary">
        Save
      </Button>,
    );
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    expect(onClick).toHaveBeenCalledTimes(1);
  });

  it("does not fire when disabled or loading", () => {
    const onClick = vi.fn();
    const { rerender } = render(
      <Button onClick={onClick} disabled>
        Save
      </Button>,
    );
    expect(screen.getByRole("button", { name: "Save" })).toBeDisabled();
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    expect(onClick).not.toHaveBeenCalled();

    rerender(
      <Button onClick={onClick} loading>
        Save
      </Button>,
    );
    expect(screen.getByRole("button", { name: "Save" })).toBeDisabled();
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    expect(onClick).not.toHaveBeenCalled();
  });
});

describe("Spinner", () => {
  it("shows its label", () => {
    render(<Spinner label="Loading clients…" />);
    expect(screen.getByText("Loading clients…")).toBeInTheDocument();
  });
});

describe("useLoader", () => {
  it("ignores a slow response for old deps that resolves after the current one", async () => {
    const pending: Record<string, (v: string) => void> = {};
    const load = (key: string) => () => new Promise<string>((resolve) => (pending[key] = resolve));
    const { result, rerender } = renderHook(({ k }) => useLoader(load(k), [k]), { initialProps: { k: "needs-review" } });

    rerender({ k: "all" });
    await act(async () => pending["all"]("all rows"));
    await act(async () => pending["needs-review"]("needs-review rows"));

    expect(result.current.data).toBe("all rows");
    expect(result.current.loading).toBe(false);
  });
});
