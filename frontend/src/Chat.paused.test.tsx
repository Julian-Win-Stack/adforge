import { cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, test, vi } from "vitest";
import { Chat } from "./Chat";
import type { CardPlan, FreeAdsLimit, Message, PlanCard } from "./api";

// The money stop on the page (spec #1535, ticket #1539): a paused account sees the stop box by
// the message box, and a message the server refuses keeps the owner's words in the box.

const NOW = "2026-12-10T10:00:00Z";
const PAUSED_SENTENCE = "You've reached the limit for your free ads. Want to keep going?";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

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
      choices: [idea("Hot all morning"), idea("Fits the cup holder"), idea("Ten-year guarantee")],
      pick: 0,
    },
  ],
  state: "open",
  answer: null,
};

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

const OPEN: FreeAdsLimit = {
  left: 2,
  free_left: 2,
  first_product: true,
  asked: false,
  paused: false,
};
const PAUSED: FreeAdsLimit = { ...OPEN, paused: true };

/** Opens a chat whose poll says `limit`; a message sent is refused as paused when `refuse`. */
async function chatWith(limit: FreeAdsLimit, { card = false, refuse = false } = {}) {
  const messages = [
    said("user", "Make an ad for https://shop.example/mug", { seq: 1 }),
    said("agent", "Your ad is ready.", { seq: 2, ...(card ? { plan_card: IDEAS } : {}) }),
  ];
  let shown = limit;
  const sent: string[] = [];
  vi.stubGlobal("fetch", async (url: string, init?: RequestInit) => {
    if (init?.method === "POST") {
      sent.push(url);
      if (refuse) {
        shown = PAUSED;
        return Response.json(
          { detail: PAUSED_SENTENCE, code: "account_paused", ad_limit: PAUSED },
          { status: 409 },
        );
      }
      return Response.json(
        { session: { id: "session-1", name: "Mug", ad_limit: shown }, message: messages[0] },
        { status: 201 },
      );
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
      onShowSidebar={() => {}}
      onSent={() => {}}
    />,
  );
  await screen.findByText("Make an ad for");
  return sent;
}

test("a paused chat shows the stop box by the message box and no count", async () => {
  await chatWith(PAUSED);

  expect(await screen.findByText(PAUSED_SENTENCE)).toBeTruthy();
  expect(screen.queryByText(/ads? left/)).toBeNull();
});

test("a paused chat with an open Ideas card greys it and shows one stop box", async () => {
  await chatWith(PAUSED, { card: true });

  await screen.findByText(PAUSED_SENTENCE);
  const card = screen.getByRole("form", { name: "Ideas card" });
  expect(card.className).toContain("plan-card-stopped");
  expect(screen.getAllByText(PAUSED_SENTENCE)).toHaveLength(1);
  expect(within(card).getByRole("button", { name: "Make this ad" })).toHaveProperty(
    "disabled",
    true,
  );
});

test("a message refused as paused keeps the typed words and shows the stop box", async () => {
  const sent = await chatWith(OPEN, { refuse: true });
  const box = await screen.findByRole("textbox");
  expect(screen.queryByText(/ads? left/)).toBeNull();

  await userEvent.type(box, "Make the music louder.{Enter}");

  await waitFor(() => expect(sent).toHaveLength(1));
  expect(await screen.findByText(PAUSED_SENTENCE)).toBeTruthy();
  expect(screen.queryByRole("alert")).toBeNull();
  expect(box).toHaveProperty("value", "Make the music louder.");
});
