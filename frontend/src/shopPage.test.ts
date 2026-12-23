import { expect, test } from "vitest";
import { linksToShop } from "./shopPage";

const own = { url: "https://www.birch.example/candle", shared: false };
const listing = { url: "https://www.etsy.com/listing/1", shared: true };

test.each([
  ["the page as typed in", own, "https://www.birch.example/candle", true],
  ["www. left out, among words", own, "Make this one (https://birch.example/candle).", true],
  ["another page of the shop", own, "birch.example/products/soap please", true],
  ["the shop's store beside its site", own, "https://shop.birch.example/candle", true],
  ["another shop's page", own, "https://fern.example/candle", false],
  ["a name that only ends the same", own, "https://silverbirch.example/candle", false],
  ["no link", own, "Make an ad for the birch candle.", false],
  ["the same listing", listing, "https://etsy.com/listing/1/?ref=shop_home", true],
  ["another listing on a shared site", listing, "https://www.etsy.com/listing/2", false],
])("%s", (_, page, message, its) => {
  expect(linksToShop(message, page)).toBe(its);
});
