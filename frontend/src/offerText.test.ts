import { expect, test } from "vitest";
import { offerRow } from "./offerText";

test("a row splits at its first bar into the bold words and the quieter ones", () => {
  expect(offerRow("Then $20, one time | You pay $20 once | and that is all.")).toEqual({
    lead: "Then $20, one time",
    detail: "You pay $20 once | and that is all.",
  });
});

test("a line without a bar is all bold words", () => {
  expect(offerRow("  Need more than 30? ")).toEqual({ lead: "Need more than 30?", detail: "" });
});
