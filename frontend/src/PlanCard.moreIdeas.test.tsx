import { cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, test, vi } from "vitest";
import { Chat } from "./Chat";
import type { CardPlan, FreeAdsLimit, Message, PlanCard } from "./api";

// The ideas the owner didn't make stay usable after the Ideas card is answered (spec #1634):
// on the answered card itself, and in one line under the Latest versions box.

const NOW = "2026-12-12T10:00:00Z";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

function wholeAd(title: string): CardPlan {
  return {
    kind: "Gift moment",
    seconds: 15,
    title,
    built_on: "",
    opens: `${title}, the whole ad in one sentence.`,
    why: "",
    facts: ["A couple, faces shown", "No talking", "3 shots"],
    sells: "a gift for a diver",
    shots: [{ shows: "One." }, { shows: "Two." }, { shows: "Three." }],
  };
}

const TITLES = ["Real mantas become silver", "He gives it to his diver", "A friend asks about it"];

function card(more: Partial<PlanCard> = {}): PlanCard {
  return {
    id: 7,
    opening: "",
    buy: "A gift.",
    pick_why: "Mantas are what the shop is known for.",
    questions: [{ key: "plan", asks: "Which idea?", choices: TITLES.map(wholeAd), pick: 0 }],
    state: "answered",
    answer: { plan: [0] },
    made: [0],
    ...more,
  };
}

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

function answered(shown: PlanCard = card()): Message[] {
  return [
    said("user", "Make an ad for https://shop.example/manta"),
    said("agent", "", { plan_card: shown }),
    said("user", "Which idea? Real mantas become silver", {
      answers_plan_card: shown.id,
      plan_card_answer: shown.answer,
    }),
  ];
}

const VIDEO = said("agent", "", {
  ad: 1,
  attachments: [
    {
      ad: 1,
      kind: "video",
      position: 1,
      scene: null,
      url: "/media/ad1.mp4",
      scene_times: [{ scene: 1, start: 0, end: 14 }],
      seconds: 17.5,
      finished_ad: true,
    },
  ],
});

const LIMIT: FreeAdsLimit = { left: 2, free_left: 2, asked: false, paused: false, free_ads: 3 };

/** Opens a chat whose server holds `messages`, and records the text of each chat message
 * sent. */
async function chatWith(messages: Message[], limit: FreeAdsLimit | null = null) {
  const numbered = messages.map((message, index) => ({ ...message, seq: index + 1 }));
  const sent: string[] = [];
  vi.stubGlobal("fetch", async (url: string, init?: RequestInit) => {
    if (init?.method === "POST" && url.endsWith("/messages/")) {
      const { text } = JSON.parse(String(init.body)) as { text: string };
      sent.push(text);
      return Response.json(
        {
          session: { id: "session-1", name: "Manta", ad_limit: limit },
          message: said("user", text, { seq: numbered.length + sent.length }),
        },
        { status: 201 },
      );
    }
    if (url.includes("/scenes/")) return Response.json([]);
    const after = Number(new URL(url, "http://x").searchParams.get("after") ?? 0);
    return Response.json(
      numbered.filter((message) => message.seq > after),
      { headers: limit ? { "X-Ad-Limit": JSON.stringify(limit) } : {} },
    );
  });
  render(
    <Chat
      sessionId="session-1"
      title="Manta"
      sidebarOpen
      onShowSidebar={() => {}}
      onSent={() => {}}
    />,
  );
  await screen.findByText("Make an ad for");
  return sent;
}

const summary = () => screen.getByRole("button", { name: /^You chose/ });
const ideasCard = () => within(screen.getByRole("form", { name: "Ideas card" }));

/** The idea rows of the opened answered card, as the owner reads each one's buttons. */
function rowButtons(place: ReturnType<typeof within>) {
  return TITLES.map((title) => {
    const row = place.queryByText(title)?.closest(".plan-card-row");
    if (!row) return null;
    const made = row.querySelector(".plan-card-made") ? "Made · " : "";
    const buttons = within(row as HTMLElement)
      .getAllByRole("button")
      .map((button) => button.textContent);
    return `${made}${buttons.join(" · ")}`;
  });
}

test("the answered card says how many ideas are left and offers both buttons on each", async () => {
  await chatWith(answered());

  expect(summary().textContent).toBe(
    "You chose Real mantas become silver · 2 more ideas you can still make",
  );
  await userEvent.click(summary());

  expect(rowButtons(ideasCard())).toEqual([
    "Made · See the 3 shots",
    "See the 3 shots · Change this idea · Make this idea too",
    "See the 3 shots · Change this idea · Make this idea too",
  ]);
});

test("one idea left reads in the singular, and none left adds nothing", async () => {
  await chatWith(answered(card({ made: [0, 2] })));
  expect(summary().textContent).toContain(" · 1 more idea you can still make");
  cleanup();

  await chatWith(answered(card({ made: [0, 1, 2] })));
  expect(summary().textContent).toBe("You chose Real mantas become silver");
  await userEvent.click(summary());
  expect(ideasCard().queryByRole("button", { name: "Make this idea too" })).toBeNull();
});

test("Make this idea too sends the owner's own message naming the idea", async () => {
  const sent = await chatWith(answered());
  await userEvent.click(summary());

  const row = ideasCard().getByText(TITLES[1]).closest(".plan-card-row") as HTMLElement;
  await userEvent.click(within(row).getByRole("button", { name: "Make this idea too" }));

  await waitFor(() => expect(sent).toEqual(["Make idea 2 too: He gives it to his diver"]));
});

test("Change this idea opens the change box and sends what to change", async () => {
  const sent = await chatWith(answered());
  await userEvent.click(summary());
  const row = ideasCard().getByText(TITLES[2]).closest(".plan-card-row") as HTMLElement;

  await userEvent.click(within(row).getByRole("button", { name: "Change this idea" }));
  await userEvent.type(
    within(row).getByRole("textbox", { name: "What should change in this idea?" }),
    "Make it a beach dinner",
  );
  await userEvent.click(within(row).getByRole("button", { name: "Send" }));

  await waitFor(() =>
    expect(sent).toEqual(["Change idea 3 (A friend asks about it): Make it a beach dinner"]),
  );
});

test("under the finished ad one line offers the ideas left, opened and closed by See them", async () => {
  const sent = await chatWith([...answered(), VIDEO]);
  const box = await screen.findByRole("region", { name: /^Latest versions?$/ });
  const line = screen.getByText(/from your card\.$/);
  expect(line.textContent).toBe("You have 2 more ideas from your card.");
  // Directly under the box.
  expect(box.closest("li")?.nextElementSibling?.contains(line)).toBe(true);

  const see = screen.getByRole("button", { name: "See them" });
  await userEvent.click(see);
  const others = within(screen.getByRole("group", { name: "Your other ideas" }));
  expect(rowButtons(others)).toEqual([
    null,
    "See the 3 shots · Change this idea · Make this idea too",
    "See the 3 shots · Change this idea · Make this idea too",
  ]);
  const row = others.getByText(TITLES[2]).closest(".plan-card-row") as HTMLElement;
  await userEvent.click(within(row).getByRole("button", { name: "Make this idea too" }));
  await waitFor(() => expect(sent).toEqual(["Make idea 3 too: A friend asks about it"]));

  await userEvent.click(see);
  expect(screen.queryByRole("group", { name: "Your other ideas" })).toBeNull();
});

test("an idea made after it was typed in the chat counts as made", async () => {
  await chatWith([...answered(card({ made: [0, 1] })), VIDEO]);

  expect((await screen.findByText(/from your card\.$/)).textContent).toBe(
    "You have 1 more idea from your card.",
  );
});

test("an own idea typed on the card leaves all three card ideas offered", async () => {
  await chatWith([
    ...answered(card({ answer: { plan: null, idea: "Divers at night" }, made: [] })),
    VIDEO,
  ]);

  expect((await screen.findByText(/from your card\.$/)).textContent).toBe(
    "You have 3 more ideas from your card.",
  );
});

test("nothing is offered while an Ideas card is open or on a card a newer one replaced", async () => {
  const open = card({ id: 8, state: "open", answer: null, made: undefined });
  await chatWith([...answered(), VIDEO, said("agent", "", { plan_card: open })]);

  await screen.findByRole("region", { name: /^Latest versions?$/ });
  expect(screen.queryByText(/from your card\./)).toBeNull();
  expect(summary().textContent).toBe("You chose Real mantas become silver");
  await userEvent.click(summary());
  expect(screen.queryByRole("button", { name: "Make this idea too" })).toBeNull();
});

test("an older card without whole-ad ideas offers nothing", async () => {
  const older = card({
    questions: [
      {
        key: "plan",
        asks: "Which idea?",
        choices: TITLES.map((title) => ({ ...wholeAd(title), shots: undefined })),
        pick: 0,
      },
    ],
  });
  await chatWith([...answered(older), VIDEO]);

  await screen.findByRole("region", { name: /^Latest versions?$/ });
  expect(screen.queryByText(/from your card\./)).toBeNull();
  expect(summary().textContent).toBe("You chose Real mantas become silver");
});

test("with no free ads left the other ideas open with no box; Make this idea too drops it under that idea and sends nothing", async () => {
  const sent = await chatWith([...answered(), VIDEO], { ...LIMIT, left: 0, free_left: 0 });

  await userEvent.click(await screen.findByRole("button", { name: "See them" }));
  const others = within(screen.getByRole("group", { name: "Your other ideas" }));
  expect(screen.queryByText("You've used your 3 free ads. Want to make more?")).toBeNull();
  for (const button of others.getAllByRole("button", { name: "Change this idea" })) {
    expect(button).toHaveProperty("disabled", false);
  }
  const [first] = others.getAllByRole("button", { name: "Make this idea too" });
  expect(first).toHaveProperty("disabled", false);

  await userEvent.click(first);

  const row = first.closest(".plan-card-row") as HTMLElement;
  expect(within(row).getByText("You've used your 3 free ads. Want to make more?")).toBeTruthy();
  expect(screen.getAllByText("You've used your 3 free ads. Want to make more?")).toHaveLength(1);
  expect(sent).toEqual([]);
});

test("a paused account's Make this idea too stays off", async () => {
  await chatWith([...answered(), VIDEO], { ...LIMIT, left: 2, free_left: 2, paused: true });

  await userEvent.click(await screen.findByRole("button", { name: "See them" }));
  const others = within(screen.getByRole("group", { name: "Your other ideas" }));
  for (const button of others.getAllByRole("button", { name: "Make this idea too" })) {
    expect(button).toHaveProperty("disabled", true);
  }
});

test("an idea already asked for is not offered again while the agent takes it", async () => {
  await chatWith([...answered(), VIDEO, said("user", "Make idea 2 too: He gives it to his diver")]);

  expect((await screen.findByText(/from your card\.$/)).textContent).toBe(
    "You have 1 more idea from your card.",
  );
});

test("Enter in the change box sends it", async () => {
  const sent = await chatWith(answered());
  await userEvent.click(summary());
  const row = ideasCard().getByText(TITLES[1]).closest(".plan-card-row") as HTMLElement;

  await userEvent.click(within(row).getByRole("button", { name: "Change this idea" }));
  await userEvent.type(
    within(row).getByRole("textbox", { name: "What should change in this idea?" }),
    "At night{Enter}",
  );

  await waitFor(() => expect(sent).toEqual(["Change idea 2 (He gives it to his diver): At night"]));
});

test("with no free ads left the opened card shows no box until Make this idea too is pressed", async () => {
  const sent = await chatWith(answered(), { ...LIMIT, left: 0, free_left: 0 });
  await userEvent.click(summary());

  expect(screen.queryByText("You've used your 3 free ads. Want to make more?")).toBeNull();
  const [first] = ideasCard().getAllByRole("button", { name: "Make this idea too" });
  await userEvent.click(first);

  expect(await screen.findByText("You've used your 3 free ads. Want to make more?")).toBeTruthy();
  expect(sent).toEqual([]);
});

test("on a touch screen Return in the change box starts a line, and Send sends both lines", async () => {
  vi.stubGlobal("matchMedia", (query: string) => ({ matches: query === "(pointer: coarse)" }));
  const sent = await chatWith(answered());
  await userEvent.click(summary());
  const row = ideasCard().getByText(TITLES[2]).closest(".plan-card-row") as HTMLElement;

  await userEvent.click(within(row).getByRole("button", { name: "Change this idea" }));
  const box = within(row).getByRole("textbox", { name: "What should change in this idea?" });
  await userEvent.type(box, "A beach dinner{Enter}at sunset");
  expect((box as HTMLTextAreaElement).value).toBe("A beach dinner\nat sunset");
  expect(sent).toEqual([]);

  await userEvent.click(within(row).getByRole("button", { name: "Send" }));
  await waitFor(() =>
    expect(sent).toEqual(["Change idea 3 (A friend asks about it): A beach dinner\nat sunset"]),
  );
});
