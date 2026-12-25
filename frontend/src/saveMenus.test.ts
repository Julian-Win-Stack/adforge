import { expect, test } from "vitest";
import { saveMenusOff } from "./saveMenus";

test("the save menus go only while locked, and a player keeps what its controls had", () => {
  expect(saveMenusOff(true, "nofullscreen").controlsList).toBe("nofullscreen nodownload");
  expect(saveMenusOff(false, "nofullscreen")).toEqual({ controlsList: "nofullscreen" });
});
