import { describe, expect, test } from "vitest";
import { agentBlocks, cleanWords, type Run } from "./agentText";

const plain = (text: string, start: number): Run => ({ text, start, bold: false, italic: false });
const bold = (text: string, start: number): Run => ({ text, start, bold: true, italic: false });
const italic = (text: string, start: number): Run => ({ text, start, bold: false, italic: true });

describe("agentBlocks", () => {
  test("marks one bold stretch and locates every stretch in the stored text", () => {
    expect(agentBlocks("Go **bold**!")).toEqual([
      { kind: "paragraph", runs: [plain("Go ", 0), bold("bold", 5), plain("!", 11)] },
    ]);
  });

  test("splits paragraphs at blank lines and keeps a single line break", () => {
    expect(agentBlocks("One\ntwo\n\n\nThree")).toEqual([
      { kind: "paragraph", runs: [plain("One\ntwo", 0)] },
      { kind: "paragraph", runs: [plain("Three", 10)] },
    ]);
  });

  test("draws stars and underscores as italics", () => {
    expect(agentBlocks("A *calm* and _slow_ pour")).toEqual([
      {
        kind: "paragraph",
        runs: [
          plain("A ", 0),
          italic("calm", 3),
          plain(" and ", 8),
          italic("slow", 14),
          plain(" pour", 19),
        ],
      },
    ]);
  });

  test("nests italics in bold, bold in italics, and both at once", () => {
    expect(agentBlocks("**a *b* c**")[0]).toEqual({
      kind: "paragraph",
      runs: [bold("a ", 2), { text: "b", start: 5, bold: true, italic: true }, bold(" c", 7)],
    });
    expect(agentBlocks("*a **b** c*")[0]).toEqual({
      kind: "paragraph",
      runs: [italic("a ", 1), { text: "b", start: 5, bold: true, italic: true }, italic(" c", 8)],
    });
    expect(agentBlocks("***both***")[0]).toEqual({
      kind: "paragraph",
      runs: [{ text: "both", start: 3, bold: true, italic: true }],
    });
  });

  test("draws a heading line as its words without the hashes", () => {
    expect(agentBlocks("### The **plan**  \nNext")).toEqual([
      { kind: "heading", runs: [plain("The ", 4), bold("plan", 10)] },
      { kind: "paragraph", runs: [plain("Next", 19)] },
    ]);
  });

  test("draws bullet and numbered lists, even right under a paragraph", () => {
    expect(agentBlocks("Advice:\n- **One** a\n* Two\n\n3. Film\n4. Cut")).toEqual([
      { kind: "paragraph", runs: [plain("Advice:", 0)] },
      {
        kind: "list",
        ordered: false,
        first: 1,
        items: [[bold("One", 12), plain(" a", 17)], [plain("Two", 22)]],
      },
      { kind: "list", ordered: true, first: 3, items: [[plain("Film", 30)], [plain("Cut", 38)]] },
    ]);
  });

  test("draws a table with a header rule, and finds each cell in the stored text", () => {
    const text = "| Ad | Opens |\n|:---|---:|\n| **Pour** | Steam |\n| Lid |\nAfter";
    expect(agentBlocks(text)).toEqual([
      {
        kind: "table",
        head: [[plain("Ad", 2)], [plain("Opens", 7)]],
        rows: [
          [[bold("Pour", 31)], [plain("Steam", 40)]],
          [[plain("Lid", 50)], []],
        ],
      },
      { kind: "paragraph", runs: [plain("After", 56)] },
    ]);
    expect(agentBlocks("Ad | Opens\n--- | ---\nPour | Steam")[0]).toMatchObject({
      kind: "table",
      rows: [[[plain("Pour", 21)], [plain("Steam", 28)]]],
    });
  });

  test.each([
    ["a lone star", "5 * 3 = 15 and 2*"],
    ["a lone underscore", "a _ b and snake_case_name"],
    ["a bar in prose", "red | blue"],
    ["a half-written table", "| Ad | Opens |\n| Pour | Steam |"],
    ["a rule with the wrong count", "a | b\n---"],
    ["unpaired marks", "**, ****, **  **, __x__ and *one\ntwo*"],
    ["tags", '<b>x</b> <script>alert(1)</script> <i title="*x*">'],
    ["unsafe links and code", "[link](javascript:alert%281%29) `code` > quote"],
    ["a dash rule", "---"],
  ])("leaves %s as written", (_, text) => {
    const blocks = agentBlocks(text);
    expect(blocks.flatMap((block) => (block.kind === "paragraph" ? block.runs : []))).toEqual([
      plain(text, 0),
    ]);
  });

  test.each(["A lone ** and ", "**first\nsecond** and ", '<b title="**an example**">'])(
    "keeps %j as text before a valid bold stretch",
    (prefix) => {
      expect(agentBlocks(prefix + "**a name**.")[0]).toEqual({
        kind: "paragraph",
        runs: [plain(prefix, 0), bold("a name", prefix.length + 2), plain(".", prefix.length + 10)],
      });
    },
  );
});

describe("cleanWords", () => {
  const stored =
    "## Plan\n\nUse **sage** and *mint*.\n\n- One\n- Two\n\n| Ad | Opens |\n| --- | --- |\n| Pour | Steam |";

  test("returns the clean words of stored text", () => {
    expect(cleanWords(stored)).toBe("Plan\nUse sage and mint.\nOne\nTwo\nAd Opens\nPour Steam");
    expect(cleanWords("5 * 3 | red")).toBe("5 * 3 | red");
  });

  test("returns the clean words of a part of stored text", () => {
    const from = stored.indexOf("sage");
    expect(cleanWords(stored, from - 2, stored.indexOf("mint") + 4)).toBe("sage and mint");
    expect(cleanWords(stored, stored.indexOf("Pour") + 2, stored.indexOf("Steam") + 3)).toBe(
      "ur Ste",
    );
    expect(cleanWords(stored, stored.indexOf("Two"), stored.indexOf("Opens") + 2)).toBe(
      "Two\nAd Op",
    );
  });

  test("keeps the original positions of words in a formatted link label", () => {
    const text = "See [the **care guide**](https://shop.example/care) first.";
    const start = text.indexOf("care");
    expect(cleanWords(text)).toBe("See the care guide first.");
    expect(cleanWords(text, start, start + 10)).toBe("care guide");
    expect(cleanWords(text, text.indexOf("https:"), text.indexOf(")"))).toBe("");
  });
});
