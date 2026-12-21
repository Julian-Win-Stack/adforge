import { expect, test } from "vitest";
import { freeAdsLimitOf } from "./api";

// The page reads each account's own number of free ads from the server (ticket #1988).

test("the limit keeps the account's number of free ads", () => {
  const read = freeAdsLimitOf({ left: 1, free_left: 1, asked: false, paused: false, free_ads: 1 });
  expect(read?.free_ads).toBe(1);
});

test("a server from before each account had its own number reads as 3 free ads", () => {
  const read = freeAdsLimitOf({ left: 2, free_left: 2, asked: false, paused: false, added: 0 });
  expect(read).toEqual({ left: 2, free_left: 2, asked: false, paused: false, free_ads: 3 });
});
