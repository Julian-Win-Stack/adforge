import { cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { App } from "./App";
import type { FreeAdsLimit, ShopOffer } from "./api";
import { goTo } from "./goTo";

// The free-ads meter at the foot of the chat list and its Pricing window (ticket #1585): the
// count follows the account and the open chat, See pricing opens the offer, and its button
// opens Stripe's card page from a chat or from the new-chat page.

vi.mock("./goTo", () => ({ goTo: vi.fn() }));

const NOW = "2026-12-11T10:00:00Z";

const OFFER: ShopOffer = {
  kind: "card",
  founder_note: "",
  video: null,
  lines: ["First 20 shops:", "You are not charged today."],
  note: "",
  button_note: "",
  button: "Add your card",
  small_print: "By adding your card you agree to the {terms}.",
  terms_url: "/terms",
};

function free(left: number): FreeAdsLimit {
  return {
    left,
    free_left: left,
    asked: false,
    paused: false,
    free_ads: 3,
    month: null,
    offer: OFFER,
  };
}

const SAVED: FreeAdsLimit = {
  left: 32,
  free_left: 2,
  asked: false,
  paused: false,
  free_ads: 3,
  month: { kind: "free_until_launch", left: 30, of: 30, ends_at: "2027-01-10T00:00:00Z" },
  offer: null,
};

type Seen = { url: string; body: unknown };

/** The server for a signed-in shop (or staff) with one chat, `session-1`, whose polls say
 * `server.chat` and whose `me` says `server.account`. */
function fakeServer({
  account = free(2) as FreeAdsLimit | null,
  chat = free(2) as FreeAdsLimit | null,
  isStaff = false,
  ownerEmail = null as string | null,
  afterCheck = SAVED,
} = {}) {
  const server = { account, chat, seen: [] as Seen[], polls: 0, charged: false };
  vi.stubGlobal("fetch", async (url: string, init?: RequestInit) => {
    const method = init?.method ?? "GET";
    if (method === "POST") {
      server.seen.push({ url, body: JSON.parse(String(init?.body ?? "{}")) });
    }
    if (url === "/api/auth/me/") {
      return Response.json({
        email: "owner@shop.test",
        is_staff: isStaff,
        ad_limit: server.account,
      });
    }
    if (url === "/api/folders/") return Response.json([]);
    if (url === "/api/sessions/") {
      return Response.json([
        { id: "session-1", name: "Mug", created_at: NOW, folder: null, owner_email: ownerEmail },
      ]);
    }
    if (url === "/api/auth/pay/") {
      return Response.json({ url: "https://checkout.stripe.test/c/pay/cs_pay_1" }, { status: 201 });
    }
    if (url === "/api/auth/card/remove/") {
      if (server.charged) {
        return Response.json({ detail: "Your card was already charged." }, { status: 409 });
      }
      server.account = free(2);
      return Response.json({ ad_limit: server.account });
    }
    if (url === "/api/auth/card/") {
      return Response.json({ url: "https://checkout.stripe.test/c/pay/cs_1" }, { status: 201 });
    }
    if (url === "/api/auth/card/check/") {
      server.account = afterCheck;
      return Response.json({
        saved_line: "Your card is saved. You have unlimited video ads, free until launch day.",
        ad_limit: afterCheck,
      });
    }
    if (url.startsWith("/api/sessions/session-1/messages/")) {
      server.polls += 1;
      return Response.json([], { headers: { "X-Ad-Limit": JSON.stringify(server.chat) } });
    }
    return Response.json([]);
  });
  return server;
}

function meter() {
  return document.querySelector(".usage-meter");
}

beforeEach(() => {
  vi.mocked(goTo).mockClear();
  window.history.replaceState(null, "", "/");
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

test("the meter shows the account's count on the new-chat page, and See pricing opens the offer", async () => {
  const server = fakeServer();
  render(<App />);

  expect(await screen.findByText("2 of 3 free ads left")).toBeTruthy();
  await userEvent.click(screen.getByRole("button", { name: "See pricing" }));

  const pricing = screen.getByRole("dialog", { name: "Pricing" });
  expect(within(pricing).getByText("You have 2 of 3 free ads left.")).toBeTruthy();
  expect(within(pricing).getByRole("heading", { name: "First 20 shops:" })).toBeTruthy();
  await userEvent.click(within(pricing).getByRole("button", { name: "Add your card" }));

  expect(server.seen).toContainEqual({ url: "/api/auth/card/", body: {} });
  expect(goTo).toHaveBeenCalledWith("https://checkout.stripe.test/c/pay/cs_1");
});

test("from an open chat, Add your card names that chat", async () => {
  const server = fakeServer();
  window.history.replaceState(null, "", "/chats/session-1");
  render(<App />);

  await userEvent.click(await screen.findByRole("button", { name: "See pricing" }));
  await userEvent.click(screen.getByRole("button", { name: "Add your card" }));

  expect(server.seen).toContainEqual({ url: "/api/auth/card/", body: { session: "session-1" } });
});

test("the meter follows the open chat's poll: 2 of 3 becomes 1 of 3 without a reload", async () => {
  const server = fakeServer();
  window.history.replaceState(null, "", "/chats/session-1");
  render(<App />);
  expect(await screen.findByText("2 of 3 free ads left")).toBeTruthy();

  server.chat = free(1);

  await waitFor(() => expect(screen.getByText("1 of 3 free ads left")).toBeTruthy(), {
    timeout: 5000,
  });
});

test("back from Stripe at the start page, the card is checked, the line shows once, the query is cleared", async () => {
  const server = fakeServer();
  window.history.replaceState(null, "", "/?card=saved");
  render(<App />);

  expect(
    await screen.findByText(
      "Your card is saved. You have unlimited video ads, free until launch day.",
    ),
  ).toBeTruthy();
  expect(server.seen).toContainEqual({ url: "/api/auth/card/check/", body: {} });
  expect(await screen.findByText("Unlimited ads")).toBeTruthy();
  expect(screen.getByText("Card saved. Free until launch day.")).toBeTruthy();
  expect(screen.queryByRole("button", { name: "See pricing" })).toBeNull();
  expect(window.location.search).toBe("");
  expect(server.seen.filter(({ url }) => url === "/api/auth/card/check/")).toHaveLength(1);
});

test("staff reading a shop's chat see no meter for that shop", async () => {
  const server = fakeServer({
    account: null,
    isStaff: true,
    ownerEmail: "shop@shop.test",
    chat: free(1),
  });
  window.history.replaceState(null, "", "/chats/session-1");
  render(<App />);

  // The second poll starts only after the first one's limit was read.
  await waitFor(() => expect(server.polls).toBeGreaterThanOrEqual(2), { timeout: 5000 });

  expect(meter()).toBeNull();
});

test("an account with no limit has no meter", async () => {
  fakeServer({ account: null, chat: null });
  render(<App />);

  await screen.findByRole("button", { name: "Account options" });

  expect(meter()).toBeNull();
});

test("after launch, the Pricing window's Pay button opens Stripe's pay page", async () => {
  const pay: ShopOffer = { ...OFFER, kind: "pay", button: "Pay $20" };
  const server = fakeServer({ account: { ...free(0), offer: pay }, chat: null });
  render(<App />);

  await userEvent.click(await screen.findByRole("button", { name: "See pricing" }));
  await userEvent.click(screen.getByRole("button", { name: "Pay $20" }));

  expect(server.seen).toContainEqual({ url: "/api/auth/pay/", body: {} });
  expect(goTo).toHaveBeenCalledWith("https://checkout.stripe.test/c/pay/cs_pay_1");
});

async function openAccountMenu() {
  await userEvent.click(await screen.findByRole("button", { name: "Account options" }));
}

test("a shop with a card on file removes it from its account menu, after one ask", async () => {
  const server = fakeServer({ account: SAVED });
  render(<App />);
  await screen.findByText("Card saved. Free until launch day.");
  await openAccountMenu();
  await userEvent.click(screen.getByRole("menuitem", { name: "Remove my card" }));
  const asks = within(screen.getByRole("dialog", { name: "Remove your card?" }));
  expect(
    asks.getByText("You are not charged. Downloading locks again until you add a card."),
  ).toBeTruthy();
  await userEvent.click(asks.getByRole("button", { name: "Keep it" }));
  expect(server.seen).toEqual([]);

  await openAccountMenu();
  await userEvent.click(screen.getByRole("menuitem", { name: "Remove my card" }));
  await userEvent.click(screen.getByRole("button", { name: "Remove my card" }));

  expect(await screen.findByText("2 of 3 free ads left")).toBeTruthy();
  expect(screen.queryByRole("dialog")).toBeNull();
  expect(server.seen).toEqual([{ url: "/api/auth/card/remove/", body: {} }]);
  await openAccountMenu();
  expect(screen.queryByRole("menuitem", { name: "Remove my card" })).toBeNull();
});

test("a card charged while its window was open says so and stays", async () => {
  const server = fakeServer({ account: SAVED });
  server.charged = true;
  render(<App />);
  await openAccountMenu();
  await userEvent.click(screen.getByRole("menuitem", { name: "Remove my card" }));
  await userEvent.click(screen.getByRole("button", { name: "Remove my card" }));

  expect(await screen.findByText("Your card was already charged.")).toBeTruthy();
});

test("a shop whose month is paid has no card to remove", async () => {
  fakeServer({ account: { ...SAVED, month: { ...SAVED.month!, kind: "paid" } } });
  render(<App />);
  await openAccountMenu();

  expect(screen.getByRole("menuitem", { name: "Sign out" })).toBeTruthy();
  expect(screen.queryByRole("menuitem", { name: "Remove my card" })).toBeNull();
});
