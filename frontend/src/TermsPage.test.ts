import { expect, test } from "vitest";
import { termsBlocks } from "./TermsPage";

test("a heading followed straight by a line keeps that line as a paragraph", () => {
  expect(termsBlocks("# Terms\n\n## 1. Definitions\nIn these Terms: words.\nMore words.")).toEqual([
    { kind: "title", text: "Terms" },
    { kind: "section", text: "1. Definitions" },
    { kind: "paragraph", text: "In these Terms: words. More words." },
  ]);
});
