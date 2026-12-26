import { cleanup, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { Chat } from "./Chat";
import type { FreeAdsLimit, Message, ShopOffer } from "./api";
import { goTo } from "./goTo";

// Paying in the app (spec #1544, ticket #1548): after launch, and after a failed launch-day
// charge, the stop box's Pay button opens Stripe's pay page; back in the chat the payment is
// checked and the count says this month.

vi.mock("./goTo", () => ({ goTo: vi.fn() }));

const NOW = "2026-12-10T10:00:00Z";

beforeEach(() => {
  vi.mocked(goTo).mockClear();
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

function said(role: Message["role"], text: string, more: Partial<Message> = {}): Message {
  return {
    seq: 0,
    role,
    text,
    level: "",
    created_at: NOW,
    attachments: [],
    step: null,
    suggested_note: null,
    ...more,
  };
}

const PAY: ShopOffer = {
  kind: "pay",
  founder_note: "",
  video: null,
  lines: [
    "Founding shop offer. First 20 shops only.",
    "30 video ads a month.",
    "One payment of $20 for your first month. No subscription.",
  ],
  note: "",
  button_note: "",
  button: "Pay $20",
  small_print: "By paying you agree to the {terms}.",
  terms_url: "/terms",
};

const RETRY: ShopOffer = {
  ...PAY,
  kind: "retry",
  lines: ["We couldn't charge your card. Pay $20 to keep your 30 ads a month."],
};

const USED: FreeAdsLimit = {
  left: 0,
  free_left: 0,
  asked: false,
  paused: false,
  free_ads: 3,
  month: null,
  offer: PAY,
};

const PAID: FreeAdsLimit = {
  ...USED,
  left: 30,
  offer: null,
  month: { kind: "paid", left: 30, of: 30, ends_at: "2027-01-09T10:00:00Z" },
};

type Seen = { url: string; body: unknown };

async function chatWith(
  limit: FreeAdsLimit,
  {
    backFromCard = false,
    afterCheck = limit,
    payFails = false,
  }: { backFromCard?: boolean; afterCheck?: FreeAdsLimit; payFails?: boolean } = {},
) {
  const messages = [
    said("user", "Make another ad.", { seq: 1 }),
    said("notice", "I can't start another ad in this chat.", {
      seq: 2,
      level: "info",
      wants_more_ads: true,
    }),
  ];
  const seen: Seen[] = [];
  let shown = limit;
  vi.stubGlobal("fetch", async (url: string, init?: RequestInit) => {
    if (init?.method === "POST") seen.push({ url, body: JSON.parse(String(init.body ?? "{}")) });
    if (url === "/api/auth/pay/") {
      if (payFails) return Response.json({ detail: "Down." }, { status: 503 });
      return Response.json({ url: "https://checkout.stripe.test/c/pay/cs_pay_1" }, { status: 201 });
    }
    if (url === "/api/auth/card/check/") {
      shown = afterCheck;
      return Response.json({ saved_line: null, ad_limit: afterCheck });
    }
    const after = Number(new URL(url, "http://x").searchParams.get("after") ?? 0);
    return Response.json(
      messages.filter((message) => message.seq > after),
      { headers: { "X-Ad-Limit": JSON.stringify(shown) } },
    );
  });
  render(
    <Chat
      sessionId="session-1"
      title="Mug"
      sidebarOpen
      backFromCard={backFromCard}
      onShowSidebar={() => {}}
      onSent={() => {}}
    />,
  );
  await screen.findByText("Make another ad.");
  return seen;
}

test("after launch Pay opens Stripe's pay page for this chat", async () => {
  const seen = await chatWith(USED);

  await userEvent.click(await screen.findByRole("button", { name: "Pay $20" }));

  expect(seen).toContainEqual({ url: "/api/auth/pay/", body: { session: "session-1" } });
  expect(seen.some(({ url }) => url === "/api/auth/card/")).toBe(false);
  expect(goTo).toHaveBeenCalledWith("https://checkout.stripe.test/c/pay/cs_pay_1");
});

test("after a failed charge Pay opens the pay page too", async () => {
  const seen = await chatWith({ ...USED, offer: RETRY });

  await userEvent.click(await screen.findByRole("button", { name: "Pay $20" }));

  expect(seen).toContainEqual({ url: "/api/auth/pay/", body: { session: "session-1" } });
  expect(goTo).toHaveBeenCalledWith("https://checkout.stripe.test/c/pay/cs_pay_1");
});

test("back from paying the payment is checked and no ads count shows", async () => {
  const seen = await chatWith(USED, { backFromCard: true, afterCheck: PAID });

  await waitFor(() => expect(screen.queryByRole("button", { name: "Pay $20" })).toBeNull());
  expect(seen).toContainEqual({ url: "/api/auth/card/check/", body: { session: "session-1" } });
  expect(screen.queryByText(/ads? left/)).toBeNull();
});

test("back without paying the Pay box is still there", async () => {
  await chatWith(USED, { backFromCard: true });

  expect(await screen.findByRole("button", { name: "Pay $20" })).toBeTruthy();
});

test("a pay page that can't open says so and keeps the button", async () => {
  await chatWith(USED, { payFails: true });

  await userEvent.click(await screen.findByRole("button", { name: "Pay $20" }));

  expect(await screen.findByText("That didn't go through. Try again.")).toBeTruthy();
  expect(screen.getByRole("button", { name: "Pay $20" })).toHaveProperty("disabled", false);
  expect(goTo).not.toHaveBeenCalled();
});
