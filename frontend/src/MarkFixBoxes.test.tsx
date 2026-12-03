import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { useRef, type ComponentProps } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { MarkFixBoxes } from "./MarkFixBoxes";

afterEach(cleanup);

function stage(props: Omit<ComponentProps<typeof MarkFixBoxes>, "player">) {
  function Stage() {
    const player = useRef<HTMLVideoElement>(null);
    return (
      <div>
        <video ref={player} aria-label="Paused ad" />
        <MarkFixBoxes player={player} {...props} />
      </div>
    );
  }

  render(<Stage />);
  const area = screen.getByRole("group", { name: "Mark boxes on this picture", hidden: true });
  const video = screen.getByLabelText("Paused ad");
  const bounds = new DOMRect(10, 20, 400, 600);
  Object.defineProperties(video, {
    videoWidth: { value: 300 },
    videoHeight: { value: 600 },
    getBoundingClientRect: { value: () => bounds },
  });
  area.getBoundingClientRect = () => bounds;
  return area;
}

function drag(target: HTMLElement, from: [number, number], to: [number, number]) {
  fireEvent.pointerDown(target, {
    pointerId: 1,
    isPrimary: true,
    button: 0,
    clientX: from[0],
    clientY: from[1],
  });
  fireEvent.pointerMove(target, { pointerId: 1, clientX: to[0], clientY: to[1] });
  fireEvent.pointerUp(target, { pointerId: 1, clientX: to[0], clientY: to[1] });
}

describe("the box tool's video surface", () => {
  const first = { x: 0.5, y: 0.4, w: 0.4, h: 0.3 };

  it("pauses on a draw and sends the same box forward or backward", () => {
    const onBox = vi.fn();
    const onStart = vi.fn();
    const area = stage({ enabled: true, boxes: [], onBox, onStart });

    drag(area, [210, 260], [330, 440]);
    drag(area, [330, 440], [210, 260]);

    expect(onStart).toHaveBeenCalledTimes(2);
    expect(onBox.mock.calls).toEqual([[first], [first]]);
  });

  it("ignores a drag in a letterbox or a tiny drag", () => {
    const onBox = vi.fn();
    const onStart = vi.fn();
    const area = stage({ enabled: true, boxes: [], onBox, onStart });

    drag(area, [40, 200], [330, 440]);
    drag(area, [210, 260], [213, 261]);

    expect(onStart).toHaveBeenCalledTimes(1);
    expect(onBox).not.toHaveBeenCalled();
  });

  it("ignores another drag with three boxes", () => {
    const onBox = vi.fn();
    const onStart = vi.fn();
    const area = stage({ enabled: true, boxes: [first, first, first], onBox, onStart });

    drag(area, [210, 260], [330, 440]);

    expect(onStart).not.toHaveBeenCalled();
    expect(onBox).not.toHaveBeenCalled();
  });

  it("discards a box whose frame moved before the drag ended", () => {
    const onBox = vi.fn();
    const area = stage({ enabled: true, boxes: [], onBox, onStart: vi.fn() });
    fireEvent.pointerDown(area, {
      pointerId: 1,
      isPrimary: true,
      button: 0,
      clientX: 210,
      clientY: 260,
    });
    fireEvent.seeking(screen.getByLabelText("Paused ad"));
    fireEvent.pointerUp(area, { pointerId: 1, clientX: 330, clientY: 440 });

    expect(onBox).not.toHaveBeenCalled();
  });
});
