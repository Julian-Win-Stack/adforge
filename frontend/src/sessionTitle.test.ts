import { expect, test } from "vitest";
import { sessionTitle } from "./sessionTitle";

const GMAIL = "https://mail.google.com/mail/?authuser=me@x.example#all/18f0000000000001";
const INSTANTLY = "https://app.instantly.ai/app/unibox/kX3vT0-Thread_1?mode=emode_focused";

test.each([
  [`Pine & Thread ${GMAIL}`, "Pine & Thread"],
  [`${INSTANTLY} Juniper Knits`, "Juniper Knits"],
  [`Moss Garden · ${INSTANTLY}`, "Moss Garden"],
  [`https://moss.example/products/clay-pot ${GMAIL}`, "Clay Pot · moss.example"],
  [GMAIL, "Untitled"],
  ["Mugs  and bowls -", "Mugs  and bowls -"],
])("staff see a chat's name without its shop's thread link: %s", (name, shown) => {
  expect(sessionTitle({ name }, { staff: true })).toBe(shown);
});

test("a shop's own chat name shows as it always did", () => {
  expect(sessionTitle({ name: `Pine ${GMAIL}` })).toBe(`Pine ${GMAIL}`);
});
