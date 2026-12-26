import { cleanup, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, test, vi } from "vitest";
import type { FreeAdsLimit, OfferMonth, ShopOffer } from "./api";
import { meterOf, PricingWindow, pricingCountLine } from "./UsageMeter";

// The free-ads meter at the foot of the chat list and its Pricing window (ticket #1585):
// every row of the ticket's states table, as words.

afterEach(cleanup);

const offer = (kind: ShopOffer["kind"]): ShopOffer => ({
  kind,
  founder_note: "Hi, I'm Julian.",
  video: null,
  lines: ["First 20 shops:", "One line."],
  note: "",
  button_note: "",
  button: kind === "card" ? "Add your card" : "Pay $20",
  small_print: "By adding your card you agree to the {terms}.",
  terms_url: "/terms",
});

const month = (kind: OfferMonth["kind"], left: number, of = 30): OfferMonth => ({
  kind,
  left,
  of,
  ends_at: "2027-01-10T00:00:00Z",
});

function limit(more: Partial<FreeAdsLimit>): FreeAdsLimit {
  return { left: 3, free_left: 3, asked: false, paused: false, free_ads: 3, ...more };
}

test("no card, 2 free left: a count of 3 with a bar, and See pricing", () => {
  const meter = meterOf(limit({ left: 2, free_left: 2, month: null, offer: offer("card") }));
  expect(meter).toEqual({ text: "2 of 3 free ads left", bar: 2 / 3, saved: false, pricing: true });
  expect(pricingCountLine(limit({ left: 2, free_left: 2 }))).toBe("You have 2 of 3 free ads left.");
});

test("no card, 0 left: the count says so, and the window says the free ads are used", () => {
  const used = limit({ left: 0, free_left: 0, month: null, offer: offer("card") });
  expect(meterOf(used)).toEqual({
    text: "0 of 3 free ads left",
    bar: 0,
    saved: false,
    pricing: true,
  });
  expect(pricingCountLine(used)).toBe("You have used your 3 free ads.");
});

test("card saved before launch: unlimited with no bar, the saved line, no link", () => {
  const saved = limit({
    left: 30,
    free_left: 0,
    month: month("free_until_launch", 30),
    offer: null,
  });
  expect(meterOf(saved)).toEqual({
    text: "Unlimited ads",
    bar: null,
    saved: true,
    pricing: false,
  });
  expect(pricingCountLine(saved)).toBe("You have unlimited ads.");
});

test("staff raised the free ads to 6 and no card: a count of 6 with a bar", () => {
  const raised = limit({ left: 3, free_left: 3, free_ads: 6, month: null, offer: offer("card") });
  expect(meterOf(raised)).toEqual({
    text: "3 of 6 free ads left",
    bar: 0.5,
    saved: false,
    pricing: true,
  });
});

test("an account with 1 free ad: 1 free ad left, then Free ad used", () => {
  const one = limit({ left: 1, free_left: 1, free_ads: 1, month: null, offer: offer("card") });
  expect(meterOf(one)).toEqual({ text: "1 free ad left", bar: 1, saved: false, pricing: true });
  expect(pricingCountLine(one)).toBe("You have 1 free ad left.");
  const used = limit({ left: 0, free_left: 0, free_ads: 1, month: null, offer: offer("card") });
  expect(meterOf(used)).toEqual({ text: "Free ad used", bar: 0, saved: false, pricing: true });
  expect(pricingCountLine(used)).toBe("You have used your free ad.");
});

test("paid after launch: unlimited with no bar, no link", () => {
  const paid = limit({ left: 28, free_left: 0, month: month("paid", 28), offer: null });
  expect(meterOf(paid)).toEqual({
    text: "Unlimited ads",
    bar: null,
    saved: false,
    pricing: false,
  });
});

test("a failed charge shows the free count with the retry link", () => {
  expect(meterOf(limit({ left: 0, free_left: 0, month: null, offer: offer("retry") }))).toEqual({
    text: "0 of 3 free ads left",
    bar: 0,
    saved: false,
    pricing: true,
  });
});

test("a month at 0 left says so with an empty bar; its last ad still reads unlimited", () => {
  const last = limit({ left: 1, free_left: 0, month: month("paid", 1), offer: null });
  expect(meterOf(last).text).toBe("Unlimited ads");
  expect(pricingCountLine(last)).toBe("You have unlimited ads.");
  const none = limit({ left: 0, free_left: 0, month: month("paid", 0), offer: null });
  expect(meterOf(none)).toEqual({ text: "0 ads left", bar: 0, saved: false, pricing: false });
  expect(pricingCountLine(none)).toBe("You have no ads left.");
});

test("an account staff lowered to no free ads has no count of 0 of 0", () => {
  const none = limit({ left: 0, free_left: 0, free_ads: 0, month: null, offer: offer("card") });
  expect(meterOf(none).text).toBe("No free ads left");
  expect(pricingCountLine(none)).toBe("You have no ads left.");
});

test("the Pricing window shows the count and the server's offer, and its button says so", async () => {
  const onPress = vi.fn(async () => {});
  const onClose = vi.fn();
  render(
    <PricingWindow
      seenAs="meter"
      limit={limit({ left: 2, free_left: 2, offer: offer("card") })}
      onPress={onPress}
      onClose={onClose}
    />,
  );

  const pricing = screen.getByRole("dialog", { name: "Pricing" });
  expect(pricing.textContent).toContain("You have 2 of 3 free ads left.");
  expect(pricing.textContent).toContain("Hi, I'm Julian.");
  expect(pricing.textContent).toContain("First 20 shops:");
  await userEvent.click(screen.getByRole("button", { name: "Add your card" }));
  expect(onPress).toHaveBeenCalledWith("card");
  expect(
    (screen.getByRole("button", { name: "Add your card" }) as HTMLButtonElement).disabled,
  ).toBe(true);
});

test("a button that fails says try again and can be tapped again", async () => {
  const onPress = vi.fn(async () => {
    throw new Error("down");
  });
  render(
    <PricingWindow
      seenAs="meter"
      limit={limit({ left: 0, free_left: 0, offer: offer("retry") })}
      onPress={onPress}
      onClose={() => {}}
    />,
  );

  await userEvent.click(screen.getByRole("button", { name: "Pay $20" }));

  await screen.findByText("That didn't go through. Try again.");
  expect((screen.getByRole("button", { name: "Pay $20" }) as HTMLButtonElement).disabled).toBe(
    false,
  );
  expect(onPress).toHaveBeenCalledWith("retry");
});

test("Escape, the close button and a click outside close the window", async () => {
  const onClose = vi.fn();
  render(
    <PricingWindow
      seenAs="meter"
      limit={limit({ left: 2, free_left: 2, offer: offer("card") })}
      onPress={async () => {}}
      onClose={onClose}
    />,
  );

  await userEvent.click(screen.getByRole("button", { name: "Close" }));
  await userEvent.keyboard("{Escape}");
  await userEvent.click(screen.getByRole("dialog").parentElement as HTMLElement);

  expect(onClose).toHaveBeenCalledTimes(3);
});

test.each([
  ["card", "Add your card to download this ad"],
  ["pay", "Pay to download this ad"],
  ["retry", "Fix your payment to download this ad"],
] as const)(
  "opened by a locked Download, the window of a %s box is titled for the download, with no count",
  (kind, title) => {
    render(
      <PricingWindow
        seenAs="download"
        limit={limit({ left: 0, free_left: 0, offer: offer(kind) })}
        onPress={async () => {}}
        onClose={() => {}}
      />,
    );

    const pricing = screen.getByRole("dialog", { name: title });
    expect(screen.getByRole("heading", { name: title })).toBeTruthy();
    expect(pricing.textContent).not.toContain("free ad");
  },
);
