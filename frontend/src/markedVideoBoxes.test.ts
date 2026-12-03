import { describe, expect, it } from "vitest";
import { boxFromDrag, pictureArea } from "./markedVideoBoxes";

describe("boxes on the paused picture", () => {
  const player = { left: 10, top: 20, width: 400, height: 600 };
  const picture = pictureArea(player, { width: 300, height: 600 });

  it("measures the picture inside a letterboxed player", () => {
    expect(picture).toEqual({ left: 60, top: 20, width: 300, height: 600 });
    expect(pictureArea(player, { width: 800, height: 600 })).toEqual({
      left: 10,
      top: 170,
      width: 400,
      height: 300,
    });
  });

  it("saves the same normalized box in either drag direction", () => {
    const start = { x: 210, y: 260 };
    const end = { x: 330, y: 440 };
    const box = { x: 0.5, y: 0.4, w: 0.4, h: 0.3 };
    expect(boxFromDrag(picture, start, end)).toEqual(box);
    expect(boxFromDrag(picture, end, start)).toEqual(box);
  });

  it("clamps a drag to the picture and drops bars and tiny marks", () => {
    const start = { x: 353, y: 40 };
    expect(boxFromDrag(picture, start, { x: 398, y: 0 })).toEqual({
      x: 0.9767,
      y: 0,
      w: 0.0233,
      h: 0.0333,
    });
    expect(boxFromDrag(picture, { x: 58, y: 80 }, { x: 160, y: 160 })).toBeNull();
    expect(boxFromDrag(picture, start, { x: 358, y: 60 })).toBeNull();
    expect(boxFromDrag(picture, start, { x: 362, y: 50 })).toBeNull();
  });

  it("keeps a drag measuring exactly two percent on each side", () => {
    expect(boxFromDrag(picture, { x: 300, y: 500 }, { x: 306, y: 512 })).toEqual({
      x: 0.8,
      y: 0.8,
      w: 0.02,
      h: 0.02,
    });
    const fractional = { left: 112.2, top: 20, width: 303.765625, height: 600 };
    expect(
      boxFromDrag(
        fractional,
        { x: fractional.left + 0.5 * fractional.width, y: 500 },
        { x: fractional.left + 0.52 * fractional.width, y: 512 },
      ),
    ).toEqual({ x: 0.5, y: 0.8, w: 0.02, h: 0.02 });
  });
});
