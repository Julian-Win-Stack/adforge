import { expect, test } from "vitest";
import { splitAgentBold } from "./agentBold";

test("marks one bold stretch and locates every stretch in the original text", () => {
  expect(splitAgentBold("Go **bold**!")).toEqual([
    { text: "Go ", start: 0, bold: false },
    { text: "bold", start: 5, bold: true },
    { text: "!", start: 11, bold: false },
  ]);
});

test.each(["**", "****", "***words***", "**  **", "**first\nsecond**", "**first\r\nsecond**"])(
  "leaves %j as literal text",
  (text) => {
    expect(splitAgentBold(text)).toEqual([{ text, start: 0, bold: false }]);
  },
);

test.each(["A lone ** and ", "**first\nsecond** and ", '<b title="**an example**">'])(
  "preserves %j before a valid bold stretch",
  (prefix) => {
    expect(splitAgentBold(prefix + "**a name**.")).toEqual([
      { text: prefix, start: 0, bold: false },
      { text: "a name", start: prefix.length + 2, bold: true },
      { text: ".", start: prefix.length + 10, bold: false },
    ]);
  },
);
