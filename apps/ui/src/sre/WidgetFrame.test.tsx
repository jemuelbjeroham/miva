import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { WidgetGuard } from "./WidgetFrame";

function Boom({ fail }: { fail: boolean }) {
  if (fail) throw new Error("bad frame");
  return <p>fine</p>;
}

describe("WidgetGuard", () => {
  it("keeps a widget's failure inside the widget, and can try again", () => {
    vi.spyOn(console, "error").mockImplementation(() => undefined);
    const { rerender } = render(
      <WidgetGuard title="Phone calls">
        <Boom fail />
      </WidgetGuard>,
    );
    expect(screen.getByRole("alert").textContent).toMatch(/bad frame/);
    rerender(
      <WidgetGuard title="Phone calls">
        <Boom fail={false} />
      </WidgetGuard>,
    );
    fireEvent.click(screen.getByText("Try again"));
    expect(screen.getByText("fine")).toBeTruthy();
  });
});
