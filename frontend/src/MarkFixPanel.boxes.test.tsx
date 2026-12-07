import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { FixesRequest } from "./api";
import { MarkFixPanel } from "./MarkFixPanel";

beforeEach(() => vi.spyOn(HTMLMediaElement.prototype, "pause").mockImplementation(() => {}));
afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

function openPanel(size = { width: 300, height: 600 }) {
  const onSend = vi
    .fn<(fixes: FixesRequest, photos: File[], photoFixes: number[]) => Promise<void>>()
    .mockResolvedValue(undefined);
  render(
    <MarkFixPanel
      source={{
        label: "Ad 2",
        url: "/movie.mp4",
        video: { message: 41, position: 1 },
        sceneTimes: [{ scene: 2, start: 0, end: 10 }],
      }}
      trigger={document.createElement("button")}
      onClose={vi.fn()}
      onSend={onSend}
    />,
  );

  const video = screen.getByLabelText<HTMLVideoElement>("Video to mark");
  const bounds = new DOMRect(10, 20, 400, 600);
  Object.defineProperties(video, {
    videoWidth: { value: size.width },
    videoHeight: { value: size.height },
    getBoundingClientRect: { value: () => bounds },
  });
  video.currentTime = 5;
  fireEvent.timeUpdate(video);
  const surface = screen.getByRole("group", { name: "Mark boxes on this picture" });
  surface.getBoundingClientRect = () => bounds;
  return { video, surface, onSend };
}

function draw(surface: HTMLElement, x = 210, y = 260) {
  fireEvent.pointerDown(surface, {
    pointerId: 1,
    isPrimary: true,
    button: 0,
    clientX: x,
    clientY: y,
  });
  fireEvent.pointerUp(surface, { pointerId: 1, clientX: 330, clientY: 440 });
}

function enterWords(words: string) {
  fireEvent.change(screen.getByRole("textbox", { name: "What should change here?" }), {
    target: { value: words },
  });
}

describe("marked boxes as part of a fix", () => {
  it("saves fractions of the actual picture and keeps the owner's exact words", () => {
    const { surface, onSend } = openPanel();
    draw(surface);
    enterWords("  Show the label.  ");
    fireEvent.click(screen.getByRole("button", { name: "Add fix" }));
    fireEvent.click(screen.getByRole("button", { name: "Send 1 fix" }));

    expect(onSend).toHaveBeenCalledWith(
      {
        video: { message: 41, position: 1 },
        fixes: [
          { at: 5, words: "  Show the label.  ", boxes: [{ x: 0.5, y: 0.4, w: 0.4, h: 0.3 }] },
        ],
      },
      [],
      [],
    );
  });

  it("keeps draft photos and exact words when seeking clears a box, then saves both attachments", () => {
    const { surface, onSend } = openPanel();
    const photo = new File(["photo"], "real-mug.png", { type: "image/png" });
    enterWords("  Match this picture.  ");
    fireEvent.change(screen.getByLabelText("Pictures for this fix"), {
      target: { files: [photo] },
    });
    draw(surface);
    expect(surface.querySelector(".mark-fix-box")).toBeTruthy();

    fireEvent.click(screen.getByRole("button", { name: "Forward a tenth of a second" }));
    expect(surface.querySelector(".mark-fix-box")).toBeNull();
    expect(screen.getByRole<HTMLTextAreaElement>("textbox").value).toBe("  Match this picture.  ");
    expect(screen.getByRole("img", { name: "real-mug.png" })).toBeTruthy();

    draw(surface);
    fireEvent.click(screen.getByRole("button", { name: "Add fix" }));
    expect(surface.querySelector(".mark-fix-box")).toBeNull();
    expect(screen.queryByRole("img", { name: "real-mug.png" })).toBeNull();
    expect(screen.getByText("1 picture")).toBeTruthy();

    enterWords("This second fix is plain.");
    fireEvent.click(screen.getByRole("button", { name: "Add fix" }));
    fireEvent.click(screen.getByRole("button", { name: "Send 2 fixes" }));
    expect(onSend).toHaveBeenCalledWith(
      {
        video: { message: 41, position: 1 },
        fixes: [
          {
            at: 5.1,
            words: "  Match this picture.  ",
            boxes: [{ x: 0.5, y: 0.4, w: 0.4, h: 0.3 }],
          },
          { at: 5.1, words: "This second fix is plain.", boxes: [] },
        ],
      },
      [photo],
      [1],
    );
  });

  it("turns drawing off, refuses a fourth box, and undoes the latest one", () => {
    const { surface, onSend } = openPanel();
    const tool = screen.getByRole<HTMLButtonElement>("button", { name: "Draw a box" });
    const undo = screen.getByRole<HTMLButtonElement>("button", { name: "Undo the last box" });
    expect(tool.getAttribute("aria-pressed")).toBe("true");
    expect(undo.disabled).toBe(true);
    fireEvent.click(tool);
    draw(surface);
    expect(undo.disabled).toBe(true);
    fireEvent.click(tool);
    draw(surface, 200);
    draw(surface, 210);
    draw(surface, 220);
    draw(surface, 230);
    expect(screen.getByText("Three boxes is the most for one fix.")).toBeTruthy();
    fireEvent.click(undo);
    expect(screen.queryByText("Three boxes is the most for one fix.")).toBeNull();
    enterWords("Fix the label");
    fireEvent.click(screen.getByRole("button", { name: "Add fix" }));
    fireEvent.click(screen.getByRole("button", { name: "Send 1 fix" }));

    const fixes = onSend.mock.calls[0][0];
    expect(fixes.fixes[0].boxes.map(({ x }) => x)).toEqual([0.4667, 0.5]);
  });

  it("warns about a box alone and clears draft boxes when time moves", () => {
    const { surface } = openPanel();
    draw(surface);
    expect(screen.getByRole<HTMLButtonElement>("button", { name: "Add fix" }).disabled).toBe(true);
    fireEvent.click(screen.getByRole("button", { name: "Close Mark a fix" }));
    expect(screen.getByRole("alertdialog", { name: "Leave without sending?" })).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Keep marking" }));
    enterWords("Keep these words");
    fireEvent.click(screen.getByRole("button", { name: "Forward a tenth of a second" }));

    expect(screen.getByRole<HTMLTextAreaElement>("textbox").value).toBe("Keep these words");
    expect(
      screen.getByRole<HTMLButtonElement>("button", { name: "Undo the last box" }).disabled,
    ).toBe(true);
  });

  it("shows saved boxes on their thumbnail and on the selected frame until it moves", () => {
    const { surface } = openPanel();
    draw(surface);
    enterWords("Fix this corner");
    fireEvent.click(screen.getByRole("button", { name: "Add fix" }));
    expect(surface.querySelector(".mark-fix-box")).toBeNull();
    const row = screen.getByRole("button", { name: /^Scene 2.*Fix this corner/ });
    expect(row.querySelector(".mark-fix-thumbnail .mark-fix-box")).toBeTruthy();
    fireEvent.click(row);
    expect(surface.querySelector(".mark-fix-box-marks.faded .mark-fix-box")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Back a tenth of a second" }));
    expect(surface.querySelector(".mark-fix-box")).toBeNull();
  });

  it("keeps saved marks within a landscape picture in the portrait thumbnail", () => {
    const { surface, video } = openPanel({ width: 600, height: 300 });
    Object.defineProperty(video, "readyState", { value: video.HAVE_CURRENT_DATA });
    vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockReturnValue({
      drawImage: vi.fn(),
    } as unknown as CanvasRenderingContext2D);
    draw(surface);
    enterWords("Fix this corner");
    fireEvent.click(screen.getByRole("button", { name: "Add fix" }));

    const row = screen.getByRole("button", { name: /^Scene 2.*Fix this corner/ });
    const fitted = row.querySelector<HTMLElement>(".mark-fix-thumbnail-picture");
    expect(fitted?.style.top).toBe("35.9375%");
    expect(fitted?.style.height).toBe("28.125%");
    expect(fitted?.querySelector("canvas")).toBeTruthy();
    expect(fitted?.querySelector(".mark-fix-box")).toBeTruthy();
  });

  it("waits for the selected frame before showing its saved marks", () => {
    const { surface, video } = openPanel();
    draw(surface);
    enterWords("Fix this corner");
    fireEvent.click(screen.getByRole("button", { name: "Add fix" }));
    let seeking = true;
    Object.defineProperty(video, "seeking", { get: () => seeking });
    fireEvent.click(screen.getByRole("button", { name: /^Scene 2.*Fix this corner/ }));
    expect(surface.querySelector(".mark-fix-box")).toBeNull();
    seeking = false;
    fireEvent.seeked(video);
    expect(surface.querySelector(".mark-fix-box")).toBeTruthy();
  });
});
