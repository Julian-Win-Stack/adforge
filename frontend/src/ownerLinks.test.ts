import { expect, test } from "vitest";
import { ownerLinks } from "./ownerLinks";

test("links are taken out of the words and named by their site and the end of their address", () => {
  expect(
    ownerLinks(
      "Which tee should I use?\nhttps://www.trainshop.example/products/all-these-trains-tee https://trainshop.example/products/mug",
    ),
  ).toEqual({
    words: "Which tee should I use?",
    links: [
      {
        href: "https://www.trainshop.example/products/all-these-trains-tee",
        label: "trainshop.example › …all-these-trains-tee",
      },
      { href: "https://trainshop.example/products/mug", label: "trainshop.example › …mug" },
    ],
  });
});

test("a full stop, comma or closing bracket after a link is not part of it", () => {
  expect(ownerLinks("See https://shop.example/a, then (https://shop.example/b). Done")).toEqual({
    words: "See, then. Done",
    links: [
      { href: "https://shop.example/a", label: "shop.example › …a" },
      { href: "https://shop.example/b", label: "shop.example › …b" },
    ],
  });
});

test("an address with no path shows only the site", () => {
  expect(ownerLinks("http://shop.example/").links).toEqual([
    { href: "http://shop.example/", label: "shop.example" },
  ]);
  expect(ownerLinks("https://www.shop.example").links[0].label).toBe("shop.example");
});

test("a link starting with www. opens on https", () => {
  expect(ownerLinks("try www.shop.example/p/red-mug").links).toEqual([
    { href: "https://www.shop.example/p/red-mug", label: "shop.example › …red-mug" },
  ]);
});

test("a message that is only links has no words left", () => {
  expect(ownerLinks("https://shop.example/a.").words).toBe("");
  expect(ownerLinks("  https://shop.example/a\nhttps://shop.example/b  ").words).toBe("");
});

test("the end of a long address is cut to about 28 characters, a query is left out", () => {
  expect(
    ownerLinks(
      "https://shop.example/products/the-very-long-name-of-a-silver-cross-necklace?variant=4",
    ).links[0].label,
  ).toBe("shop.example › …of-a-silver-cross-necklace");
});

test("words without a link are kept as written", () => {
  expect(ownerLinks("Make it  calm.\n\nNo music.")).toEqual({
    words: "Make it  calm.\n\nNo music.",
    links: [],
  });
});

test("a link between words leaves one space", () => {
  expect(ownerLinks("look at https://shop.example/a and tell me").words).toBe(
    "look at and tell me",
  );
});

test("a full stop after a link that ends a question is not left behind", () => {
  expect(ownerLinks("Which one? https://shop.example/a https://shop.example/b.").words).toBe(
    "Which one?",
  );
});
