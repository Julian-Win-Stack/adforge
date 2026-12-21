import { cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, test, vi } from "vitest";
import { Chat } from "./Chat";
import type { CardPlan, FreeAdsLimit, Message, PlanCard } from "./api";

// The free ad limit on the page (spec #1535, ticket #1536): the count line by the message box,
// the Ideas card's tick limit and count, and the stop box at 0 left.

const NOW = "2026-12-10T10:00:00Z";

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

const LIMIT: FreeAdsLimit = {
  left: 3,
  free_left: 3,
  asked: false,
  paused: false,
  free_ads: 3,
};

/** Opens a chat whose server holds an Ideas card and says `limit` on each poll; an answer is
 * refused with `refusal` when one is given. */
async function chatWith(
  limit: FreeAdsLimit | null,
  refusal?: Record<string, unknown>,
  { someoneElses = false, askFails = false } = {},
) {
  const messages = [
    said("user", "Make an ad for https://shop.example/mug", { seq: 1 }),
    said("agent", "", { seq: 2, plan_card: IDEAS }),
  ];
  const posted: unknown[] = [];
  let shown = limit;
  vi.stubGlobal("fetch", async (url: string, init?: RequestInit) => {
    if (url === "/api/auth/more-ads/") {
      posted.push({ asked: JSON.parse(String(init?.body)) });
      if (askFails) return Response.json({ detail: "Down." }, { status: 502 });
      shown = { ...(shown as FreeAdsLimit), asked: true };
      return Response.json({ ad_limit: shown }, { status: 201 });
    }
    if (init?.method === "POST") {
      posted.push(JSON.parse(String(init.body)));
      if (refusal) {
        shown = refusal.ad_limit as FreeAdsLimit;
        return Response.json(refusal, { status: 409 });
      }
      return Response.json(
        { session: { id: "session-1", name: "Mug", ad_limit: shown }, message: messages[0] },
        { status: 201 },
      );
    }
    const after = Number(new URL(url, "http://x").searchParams.get("after") ?? 0);
    return Response.json(
      messages.filter((message) => message.seq > after),
      { headers: shown ? { "X-Ad-Limit": JSON.stringify(shown) } : {} },
    );
  });
  render(
    <Chat
      sessionId="session-1"
      title="Mug"
      sidebarOpen
      someoneElses={someoneElses}
      onShowSidebar={() => {}}
      onSent={() => {}}
    />,
  );
  await screen.findByText("Make an ad for");
  return posted;
}

const card = () => screen.getByRole("form", { name: "Ideas card" });
const row = (name: string) => within(card()).getByRole("button", { name });

/** With no ad left, the stop box drops only when the owner presses Make (ticket #1988). */
async function pressMake() {
  await userEvent.click(await within(card()).findByRole("button", { name: /^Make / }));
}

test("a chat that isn't limited shows no count", async () => {
  await chatWith(null);

  expect(screen.queryByText(/ads? left/)).toBeNull();
  expect(screen.queryByText(/This uses/)).toBeNull();
});

test("the card ticks at most the ads left without showing a count", async () => {
  const posted = await chatWith({ ...LIMIT, left: 2, free_left: 2 });

  await userEvent.click(row("Fits the cup holder"));
  await waitFor(() => expect(row("Ten-year guarantee")).toHaveProperty("disabled", true));
  expect(screen.queryByText(/ads? left|This uses/)).toBeNull();

  expect(row("Hot all morning")).toHaveProperty("disabled", false);
  expect(within(card()).getByRole("textbox", { name: "Or describe your own idea" })).toHaveProperty(
    "disabled",
    true,
  );

  await userEvent.click(within(card()).getByRole("button", { name: "Make 2 ads" }));

  await waitFor(() => expect(posted).toHaveLength(1));
  expect(posted[0]).toEqual({ choices: {}, ideas: [0, 1] });
});

test("with added ads there is still no count", async () => {
  await chatWith({ ...LIMIT, left: 4, free_left: 1 });

  await userEvent.click(row("Fits the cup holder"));
  expect(screen.queryByText(/ads? left|This uses/)).toBeNull();
});

test("at 0 left the owner can tick ideas, and Make drops the stop box and sends nothing", async () => {
  const posted = await chatWith({ ...LIMIT, left: 0, free_left: 0 });

  await userEvent.click(row("Fits the cup holder"));
  expect(screen.queryByRole("status")).toBeNull();
  expect(screen.queryByText(/ads? left|This uses/)).toBeNull();
  expect(row("Fits the cup holder")).toHaveProperty("disabled", false);
  expect(within(card()).getByRole("textbox", { name: "Or describe your own idea" })).toHaveProperty(
    "disabled",
    false,
  );

  await userEvent.click(within(card()).getByRole("button", { name: "Make 2 ads" }));

  expect(await screen.findByRole("status")).toHaveProperty(
    "textContent",
    "You've used your 3 free ads. Want to make more?",
  );
  expect(posted).toEqual([]);
});

test("with 1 ad left a tap moves the tick, and the hint says pick one", async () => {
  const posted = await chatWith({ ...LIMIT, left: 1, free_left: 1 });

  expect(within(card()).getByText("Pick one.")).toBeTruthy();
  expect(row("Hot all morning").getAttribute("aria-pressed")).toBe("true");
  expect(row("Fits the cup holder")).toHaveProperty("disabled", false);

  await userEvent.click(row("Fits the cup holder"));

  expect(row("Fits the cup holder").getAttribute("aria-pressed")).toBe("true");
  expect(row("Hot all morning").getAttribute("aria-pressed")).toBe("false");
  await userEvent.click(within(card()).getByRole("button", { name: "Make this ad" }));
  await waitFor(() => expect(posted).toHaveLength(1));
  expect(posted[0]).toEqual({ choices: {}, ideas: [1] });
});

test("with 1 ad left the owner's own idea can be the one ad, and a tap takes it back", async () => {
  const posted = await chatWith({ ...LIMIT, left: 1, free_left: 1 });
  const box = within(card()).getByRole("textbox", { name: "Or describe your own idea" });

  await userEvent.type(box, "A mug at a picnic");

  expect(row("Hot all morning").getAttribute("aria-pressed")).toBe("false");
  expect(box.className).not.toContain("plan-card-idea-not-chosen");

  await userEvent.click(row("Fits the cup holder"));

  expect(row("Fits the cup holder").getAttribute("aria-pressed")).toBe("true");
  expect(box).toHaveProperty("value", "A mug at a picnic");
  expect(box.className).toContain("plan-card-idea-not-chosen");

  await userEvent.type(box, "!");

  expect(row("Fits the cup holder").getAttribute("aria-pressed")).toBe("false");
  await userEvent.click(within(card()).getByRole("button", { name: "Make this ad" }));
  await waitFor(() => expect(posted).toHaveLength(1));
  expect(posted[0]).toEqual({ choices: {}, idea: "A mug at a picnic!" });
});

test("with 1 ad left a tapped idea is sent without the words left in the box", async () => {
  const posted = await chatWith({ ...LIMIT, left: 1, free_left: 1 });

  await userEvent.type(
    within(card()).getByRole("textbox", { name: "Or describe your own idea" }),
    "A mug at a picnic",
  );
  await userEvent.click(row("Fits the cup holder"));
  await userEvent.click(within(card()).getByRole("button", { name: "Make this ad" }));

  await waitFor(() => expect(posted).toHaveLength(1));
  expect(posted[0]).toEqual({ choices: {}, ideas: [1] });
});

test("a pick the server refuses at the limit shows the stop box, not an error line", async () => {
  const used = { ...LIMIT, left: 0, free_left: 0 };
  await chatWith(
    { ...LIMIT, left: 1, free_left: 1 },
    {
      detail: "You've used your 3 free ads. Want to make more?",
      code: "ad_limit",
      ad_limit: used,
    },
  );

  await userEvent.click(within(card()).getByRole("button", { name: "Make this ad" }));

  expect(await screen.findByRole("status")).toHaveProperty(
    "textContent",
    "You've used your 3 free ads. Want to make more?",
  );
  expect(screen.queryByRole("alert")).toBeNull();
});

test("the stop box asks for more ads once, then says it asked", async () => {
  const posted = await chatWith({ ...LIMIT, left: 0, free_left: 0 });
  await pressMake();

  await userEvent.click(await screen.findByRole("button", { name: "Ask for more ads" }));

  expect(await screen.findByText("Asked. We'll email you.")).toBeTruthy();
  expect(screen.queryByRole("button", { name: "Ask for more ads" })).toBeNull();
  expect(posted).toEqual([{ asked: { session: "session-1" } }]);
});

test("an account that already asked sees that it asked, not the button", async () => {
  await chatWith({ ...LIMIT, left: 0, free_left: 0, asked: true });
  await pressMake();

  expect(await screen.findByText("Asked. We'll email you.")).toBeTruthy();
  expect(screen.queryByRole("button", { name: "Ask for more ads" })).toBeNull();
});

test("an account with 1 free ad is told it used its free ad", async () => {
  await chatWith({ ...LIMIT, left: 0, free_left: 0, free_ads: 1 });
  await pressMake();

  expect(await screen.findByText("You've used your free ad. Want to make more?")).toBeTruthy();
});

test("an ask that fails says so and keeps the button", async () => {
  await chatWith({ ...LIMIT, left: 0, free_left: 0 }, undefined, { askFails: true });
  await pressMake();

  await userEvent.click(await screen.findByRole("button", { name: "Ask for more ads" }));

  expect(await screen.findByText("That didn't go through. Try again.")).toBeTruthy();
  expect(screen.getByRole("button", { name: "Ask for more ads" })).toBeTruthy();
});

test("staff reading a shop's stopped chat see why, with no Ask button", async () => {
  await chatWith({ ...LIMIT, left: 0, free_left: 0 }, undefined, { someoneElses: true });
  await pressMake();

  expect(await screen.findByText("You've used your 3 free ads. Want to make more?")).toBeTruthy();
  expect(screen.queryByRole("button", { name: "Ask for more ads" })).toBeNull();
});
