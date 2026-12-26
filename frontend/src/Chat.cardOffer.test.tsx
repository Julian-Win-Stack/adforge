import { cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { Chat } from "./Chat";
import type { CardPlan, FreeAdsLimit, Message, PlanCard, ShopOffer } from "./api";
import { goTo } from "./goTo";

// The founding offer in the stop box (spec #1544, ticket #1546): the offer takes the place of
// "Ask for more ads", its button opens Stripe's card page, and back in the chat the card is
// checked, the saved line shows once and the count says this month.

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

function idea(title: string): CardPlan {
  return {
    kind: "Product demo",
    seconds: 15,
    title,
    built_on: `What ${title} is built on.`,
    opens: `Opens on ${title}.`,
    why: `Why ${title} works.`,
  };
}

const IDEAS: PlanCard = {
  id: 7,
  opening: "Here are three ideas.",
  buy: "A considered buy.",
  questions: [
    {
      key: "plan",
      asks: "Which idea?",
      choices: [idea("Hot all morning"), idea("Fits the cup holder")],
      pick: 0,
    },
  ],
  state: "open",
  answer: null,
};

const OFFER: ShopOffer = {
  kind: "card",
  founder_note: "Hi, I'm Julian.",
  video: null,
  lines: [
    "First 20 shops:",
    "30 free video ads now | Free until the day we launch, in a few weeks.",
    "Then $20, one time | You pay $20 once, on the day we launch, and get 30 more ads.",
  ],
  note: "Why so cheap? Each ad costs us $7 to $10 in AI to make.",
  button: "Add your card",
  button_note: "You are not charged today.",
  small_print:
    "Your card is charged $20 once, on the day AdForge launches. By adding your card you agree to the {terms}.",
  terms_url: "/terms",
};

const USED: FreeAdsLimit = {
  left: 0,
  free_left: 0,
  asked: false,
  paused: false,
  free_ads: 3,
  month: null,
  offer: OFFER,
};

const SAVED: FreeAdsLimit = {
  ...USED,
  left: 28,
  offer: null,
  month: { kind: "free_until_launch", left: 28, of: 30, ends_at: "2027-01-09T10:00:00Z" },
};

type Seen = { url: string; body: unknown };

/** A chat whose server says `limit` on each poll, with an ads-limit notice (or an Ideas card
 * with `card`). The card endpoints answer as Stripe and the server would. */
async function chatWith(
  limit: FreeAdsLimit,
  {
    card = false,
    backFromCard = false,
    afterCheck = limit,
    someoneElses = false,
    cardFails = false,
  }: {
    card?: boolean;
    backFromCard?: boolean;
    afterCheck?: FreeAdsLimit;
    someoneElses?: boolean;
    cardFails?: boolean;
  } = {},
) {
  const messages = card
    ? [
        said("user", "Make an ad for https://shop.example/mug", { seq: 1 }),
        said("agent", "", { seq: 2, plan_card: IDEAS }),
      ]
    : [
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
    if (url === "/api/auth/card/") {
      if (cardFails) return Response.json({ detail: "Down." }, { status: 503 });
      return Response.json({ url: "https://checkout.stripe.test/c/pay/cs_1" }, { status: 201 });
    }
    if (url === "/api/auth/card/check/") {
      shown = afterCheck;
      const savedLine = afterCheck.month
        ? "Your card is saved. You have unlimited video ads, free until launch day."
        : null;
      return Response.json({ saved_line: savedLine, ad_limit: afterCheck });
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
      someoneElses={someoneElses}
      backFromCard={backFromCard}
      onShowSidebar={() => {}}
      onSent={() => {}}
    />,
  );
  await screen.findByText(card ? "Make an ad for" : "Make another ad.");
  return seen;
}

test("at 0 left the offer shows in place of the sentence and the Ask button", async () => {
  await chatWith(USED);

  const headline = await screen.findByRole("heading", { name: "First 20 shops:" });
  const rows = within(headline.parentElement as HTMLElement).getAllByRole("listitem");
  expect(rows).toHaveLength(2);
  expect(within(rows[0]).getByText("30 free video ads now")).toBeTruthy();
  expect(within(rows[0]).getByText("Free until the day we launch, in a few weeks.")).toBeTruthy();
  expect(within(rows[1]).getByText("Then $20, one time")).toBeTruthy();
  expect(screen.getByText("Hi, I'm Julian.")).toBeTruthy();
  expect(screen.getByText("Why so cheap? Each ad costs us $7 to $10 in AI to make.")).toBeTruthy();
  expect(screen.getByText("You are not charged today.")).toBeTruthy();
  expect(screen.queryByText("You've used your 3 free ads. Want to make more?")).toBeNull();
  expect(screen.queryByRole("button", { name: "Ask for more ads" })).toBeNull();
  const terms = screen.getByRole("link", { name: "Terms" });
  expect(terms.getAttribute("href")).toBe("/terms");
  expect(terms.closest("p")?.textContent).toBe(
    "Your card is charged $20 once, on the day AdForge launches. By adding your card you agree to the Terms.",
  );
});

test("Add your card opens Stripe's card page for this chat", async () => {
  const seen = await chatWith(USED);

  await userEvent.click(await screen.findByRole("button", { name: "Add your card" }));

  expect(seen).toContainEqual({ url: "/api/auth/card/", body: { session: "session-1" } });
  expect(goTo).toHaveBeenCalledWith("https://checkout.stripe.test/c/pay/cs_1");
});

test("the offer shows in an Ideas card's stop box too, once Make is pressed", async () => {
  await chatWith(USED, { card: true });

  const card = within(screen.getByRole("form", { name: "Ideas card" }));
  expect(screen.queryByRole("button", { name: "Add your card" })).toBeNull();
  await userEvent.click(await card.findByRole("button", { name: /^Make / }));
  expect(await screen.findAllByRole("button", { name: "Add your card" })).toHaveLength(1);
});

test("with no offer the stop box is as before", async () => {
  await chatWith({ ...USED, offer: null });

  expect(await screen.findByText("You've used your 3 free ads. Want to make more?")).toBeTruthy();
  expect(screen.getByRole("button", { name: "Ask for more ads" })).toBeTruthy();
  expect(screen.queryByRole("button", { name: "Add your card" })).toBeNull();
});

test("back from Stripe the card is checked, the saved line shows once and the box goes", async () => {
  const seen = await chatWith(USED, { backFromCard: true, afterCheck: SAVED });

  expect(
    await screen.findByText(
      "Your card is saved. You have unlimited video ads, free until launch day.",
    ),
  ).toBeTruthy();
  expect(screen.queryByText(/ads? left/)).toBeNull();
  expect(seen).toContainEqual({ url: "/api/auth/card/check/", body: { session: "session-1" } });
  expect(screen.queryByRole("button", { name: "Add your card" })).toBeNull();
});

test("back from Stripe without a card the offer is still there", async () => {
  await chatWith(USED, { backFromCard: true });

  expect(await screen.findByRole("button", { name: "Add your card" })).toBeTruthy();
  expect(screen.queryByText(/Your card is saved/)).toBeNull();
});

test("after launch and after a failed charge the box shows their words", async () => {
  await chatWith({
    ...USED,
    offer: {
      ...OFFER,
      kind: "retry",
      founder_note: "",
      video: null,
      lines: ["We couldn't charge your card. Pay $20 to keep your 30 ads a month."],
      note: "",
      button: "Pay $20",
      button_note: "",
      small_print: "By paying you agree to the {terms}.",
    },
  });

  expect(await screen.findByRole("button", { name: "Pay $20" })).toBeTruthy();
  expect(
    screen.getByRole("heading", {
      name: "We couldn't charge your card. Pay $20 to keep your 30 ads a month.",
    }),
  ).toBeTruthy();
  expect(screen.queryByText("You are not charged today.")).toBeNull();
});

test("staff reading a shop's chat see the offer but cannot open a card page", async () => {
  const seen = await chatWith(USED, { someoneElses: true });

  await userEvent.click(await screen.findByRole("button", { name: "Add your card" }));

  expect(seen.some(({ url }) => url === "/api/auth/card/")).toBe(false);
  expect(goTo).not.toHaveBeenCalled();
});

test("a shop with a month of ads sees no ads count", async () => {
  await chatWith({ ...SAVED, left: 30, free_left: 2 }, { card: true });

  await screen.findByRole("textbox", { name: "Message" });
  await waitFor(() => expect(screen.queryByText(/ads? left/)).toBeNull());
});

test("with the month used up the stop box says all ads are used", async () => {
  await chatWith({ ...SAVED, left: 0, month: { ...SAVED.month!, left: 0 } });

  expect(await screen.findByText("You've used all your ads. Want to make more?")).toBeTruthy();
});

test("a card page that can't open says so and keeps the button", async () => {
  await chatWith(USED, { cardFails: true });

  await userEvent.click(await screen.findByRole("button", { name: "Add your card" }));

  expect(await screen.findByText("That didn't go through. Try again.")).toBeTruthy();
  expect(screen.getByRole("button", { name: "Add your card" })).toHaveProperty("disabled", false);
  expect(goTo).not.toHaveBeenCalled();
});
