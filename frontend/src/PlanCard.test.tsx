import { cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, test, vi } from "vitest";
import { Chat } from "./Chat";
import type { Message, PlanCard } from "./api";

const NOW = "2026-11-27T10:00:00Z";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

function plan(title: string, seconds = 20) {
  return {
    style: "Person talking",
    seconds,
    title,
    built_on: `What makes ${title} different.`,
    opens: `Opens on ${title}.`,
  };
}

const CARD: PlanCard = {
  id: 7,
  opening: "I read the page and looked at its photos. Here are 3 plans.",
  questions: [
    {
      key: "plan",
      asks: "Which plan?",
      choices: [
        plan("Hot all morning"),
        plan("Fits the cup holder"),
        plan("Ten-year guarantee", 25),
      ],
      pick: 0,
    },
  ],
  longer: "Want 30 seconds? Say so in the chat.",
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

/** Opens a session whose server holds `messages`, and records what the card posts. */
async function session(messages: Message[], failFirstAnswer = false) {
  const numbered = messages.map((message, index) => ({ ...message, seq: index + 1 }));
  const posted: { url: string; body: unknown }[] = [];
  vi.stubGlobal("fetch", async (url: string, init?: RequestInit) => {
    if (init?.method === "POST") {
      const sent = JSON.parse(String(init.body)) as {
        choices?: PlanCard["answer"];
        ideas?: number[];
        idea?: string;
      };
      posted.push({ url, body: sent });
      if (failFirstAnswer && posted.length === 1) {
        return Response.json({ detail: "Try answering again." }, { status: 400 });
      }
      const answer = said("user", "Which plan? “Fits the cup holder” (Person talking, 20 s)", {
        seq: numbered.length + 1,
        answers_plan_card: 7,
        plan_card_answer: {
          ...sent.choices,
          ...(sent.ideas ? { plan: sent.ideas } : {}),
          ...(sent.idea ? { idea: sent.idea } : {}),
        },
      });
      return Response.json(
        { session: { id: "session-1", name: "Mug" }, message: answer },
        {
          status: 201,
        },
      );
    }
    const after = Number(new URL(url, "http://x").searchParams.get("after") ?? 0);
    return Response.json(numbered.filter((message) => message.seq > after));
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
  await screen.findByText(numbered[0].text);
  return posted;
}

const LINK = said("user", "Make an ad for https://shop.example/mug");

test("the Ideas card shows free-form ideas, how long they run and every question's pick", async () => {
  const ideas: PlanCard = {
    ...CARD,
    longer: undefined,
    opening: "Here are three directions for your mug.",
    buy: "A considered buy for someone with a long commute.",
    pick_why: "The commute makes its spill-proof lid easy to understand.",
    questions: [
      {
        key: "plan",
        asks: "Which idea?",
        choices: [
          {
            kind: "Product demo",
            seconds: 42,
            title: "Coffee on the go",
            built_on: "Its spill-proof lid.",
            opens: "Coffee goes into the mug.",
            why: "Shows it working at once.",
          },
          {
            kind: "Gifting",
            seconds: 15,
            title: "Morning gift",
            built_on: "The bright colours.",
            opens: "A ribbon comes off.",
            why: "Gives it a gift setting.",
          },
          {
            kind: "Daily routine",
            seconds: 20,
            title: "Commuter",
            built_on: "Its handle.",
            opens: "Open on a train platform.",
            why: "Shows where it fits.",
          },
        ],
        pick: 0,
      },
      ...["Use voice-over?", "Mention the guarantee?", "Add a logo?", "Show a hand?"].map(
        (asks, i) => ({ key: `question_${i + 1}` as const, asks, choices: ["Yes", "No"], pick: 1 }),
      ),
    ],
  };
  const posted = await session([LINK, said("agent", "", { plan_card: ideas })]);
  const card = screen.getByRole("form", { name: "Ideas card" });
  expect(within(card).getByText(ideas.buy!).parentElement?.textContent).toBe(
    `${ideas.buy} ${ideas.pick_why}`,
  );
  expect(
    within(card).getByText((_, node) => node?.textContent === "Product demo · 42 s"),
  ).toBeTruthy();
  expect(within(card).getByText("Its spill-proof lid.").parentElement?.textContent).toBe(
    "Built on Its spill-proof lid. Shows it working at once.",
  );
  expect(within(card).getAllByRole("radiogroup")).toHaveLength(4);
  expect(
    within(card).getByRole("button", { name: "Coffee on the go", pressed: true }),
  ).toBeTruthy();
  expect(within(card).getAllByText("Agent's pick")).toHaveLength(5);
  expect(within(card).queryByText(/Want 30 seconds/)).toBeNull();

  expect(within(card).queryByRole("button", { name: "Use the agent's picks" })).toBeNull();
  await userEvent.click(within(card).getByRole("button", { name: "Make this ad" }));
  await waitFor(() =>
    expect(posted[0].body).toEqual({
      choices: { question_1: 1, question_2: 1, question_3: 1, question_4: 1 },
      ideas: [0],
    }),
  );
});

test("only the reference idea with a difference shows it before the owner goes ahead", async () => {
  const difference = "A cut from the presenter to the mug replaces the split screen.";
  const idea = (title: string) => ({
    ...plan(title),
    kind: "Product demo",
    why: "It shows how the mug fits their routine.",
  });
  const card: PlanCard = {
    ...CARD,
    buy: "An everyday purchase.",
    longer: undefined,
    questions: [
      {
        key: "plan",
        asks: "Which idea?",
        choices: [
          { ...idea("Follow your video"), different_from_video: difference },
          { ...idea("On the way to work"), different_from_video: "" },
          idea("A quiet morning"),
        ],
        pick: 0,
      },
    ],
  };
  await session([LINK, said("agent", "", { plan_card: card })]);

  const form = screen.getByRole("form", { name: "Ideas card" });
  const [label] = within(form).getAllByText("Different from your video");
  expect(label.getAttribute("data-passage-text")).toBeNull();
  expect(within(form).getByText(difference).getAttribute("data-passage-text")).toBe(difference);
  const recommended = within(form).getByRole("button", { name: "Follow your video" });
  expect(recommended.getAttribute("aria-pressed")).toBe("true");
});

test.each([
  { all: false, ideas: [0, 2] },
  { all: true, ideas: [0, 1, 2] },
])("the Ideas card submits several picks together ($all)", async ({ all, ideas }) => {
  const card = {
    ...CARD,
    buy: "An everyday purchase.",
    longer: undefined,
    questions: [
      ...CARD.questions,
      { key: "question_1" as const, asks: "Show a hand?", choices: ["Yes", "No"], pick: 1 },
    ],
  };
  const posted = await session([LINK, said("agent", "", { plan_card: card })]);
  const form = screen.getByRole("form", { name: "Ideas card" });
  await userEvent.click(within(form).getByRole("radio", { name: "Yes" }));
  if (all) {
    await userEvent.click(within(form).getByRole("button", { name: "Make all 3" }));
  } else {
    await userEvent.click(within(form).getByRole("button", { name: "Ten-year guarantee" }));
    const second = within(form).getByRole("button", { name: "Fits the cup holder" });
    second.focus();
    await userEvent.keyboard(" ");
    expect(within(form).getByRole("button", { name: "Make 3 ads" })).toBeTruthy();
    await userEvent.keyboard("{Enter}");
    await userEvent.click(within(form).getByRole("button", { name: "Make 2 ads" }));
    const folded = await screen.findByRole("button", {
      name: "You chose Hot all morning · Ten-year guarantee",
      expanded: false,
    });
    await userEvent.click(folded);
    expect(folded.getAttribute("aria-expanded")).toBe("true");
    expect(within(form).getByText("Ten-year guarantee")).toBeTruthy();
    expect(within(form).queryByRole("button", { name: "Ten-year guarantee" })).toBeNull();
    await userEvent.click(folded);
    expect(folded.getAttribute("aria-expanded")).toBe("false");
  }

  await waitFor(() => expect(posted[0].body).toEqual({ choices: { question_1: 0 }, ideas }));
  expect(posted).toHaveLength(1);
});

test("an open card shows 3 plans with the agent's pick chosen and both buttons ready", async () => {
  await session([LINK, said("agent", "", { plan_card: CARD })]);

  const card = screen.getByRole("form", { name: "Plan card" });
  expect(within(card).getByText(CARD.opening)).toBeTruthy();
  const plans = within(card).getByRole("group", { name: "Which plan?" });
  const options = within(plans).getAllByRole("button");
  expect(options).toHaveLength(3);
  expect(options[0].getAttribute("aria-pressed")).toBe("true");
  expect(
    within(plans).getAllByText((_, node) => node?.textContent === "Person talking · 20 s"),
  ).toHaveLength(2);
  expect(
    within(plans).getByText((_, node) => node?.textContent === "Person talking · 25 s"),
  ).toBeTruthy();
  expect(within(plans).getByText(/What makes Hot all morning different\./)).toBeTruthy();
  expect(within(plans).getByText(/Opens on Hot all morning\./)).toBeTruthy();
  expect(within(plans).getAllByText("Agent's pick")).toHaveLength(1);
  expect(within(card).getByText("Want 30 seconds? Say so in the chat.")).toBeTruthy();
  expect(within(card).getByRole("button", { name: "Make this ad" })).toHaveProperty(
    "disabled",
    false,
  );
  expect(document.body.textContent?.toLowerCase()).not.toContain("hero");
});

test("Make this ad sends the plan picked, and the card then takes no more input", async () => {
  const posted = await session([LINK, said("agent", "", { plan_card: CARD })]);

  await userEvent.click(screen.getByRole("button", { name: "Fits the cup holder" }));
  expect(screen.getByRole("button", { name: "Hot all morning", pressed: false })).toBeTruthy();
  await userEvent.click(screen.getByRole("button", { name: "Make this ad" }));

  await waitFor(() => expect(posted).toHaveLength(1));
  expect(posted[0].url).toBe("/api/sessions/session-1/plan-cards/7/answer/");
  expect(posted[0].body).toEqual({ choices: { plan: 1 } });
  await screen.findByText("Which plan? “Fits the cup holder” (Person talking, 20 s)");
  expect(screen.queryByRole("button", { name: "Make this ad" })).toBeNull();
  expect(screen.getByRole("button", { name: "You chose Fits the cup holder" })).toBeTruthy();
});

test("a card with two ideas has only the lime action", async () => {
  const card = {
    ...CARD,
    buy: "An everyday purchase.",
    questions: [
      {
        key: "plan" as const,
        asks: "Which idea?",
        choices: [plan("Hot all morning"), plan("Fits the cup holder")],
        pick: 0,
      },
    ],
  };
  await session([LINK, said("agent", "", { plan_card: card })]);
  expect(screen.queryByRole("button", { name: "Make all 3" })).toBeNull();
  expect(screen.getByRole("button", { name: "Make this ad" })).toBeTruthy();
});

test("a card answered before the page was opened shows what was chosen", async () => {
  await session([
    LINK,
    said("agent", "", { plan_card: { ...CARD, state: "answered", answer: { plan: 2 } } }),
    said("user", "Which plan? “Ten-year guarantee” (Person talking, 25 s)", {
      answers_plan_card: 7,
    }),
  ]);

  const summary = screen.getByRole("button", {
    name: "You chose Ten-year guarantee",
    expanded: false,
  });
  await userEvent.click(summary);
  expect(
    within(screen.getByRole("form", { name: "Plan card" })).getByText("Ten-year guarantee"),
  ).toBeTruthy();
  expect(screen.queryByRole("button", { name: "Ten-year guarantee" })).toBeNull();
});

test("a poll showing an answer from another tab uses the saved answer on a stale card", async () => {
  await session([
    LINK,
    said("agent", "", { plan_card: CARD }),
    said("user", "Which plan? “Ten-year guarantee” (Person talking, 25 s)", {
      answers_plan_card: 7,
      plan_card_answer: { plan: 2 },
    }),
  ]);

  expect(screen.getByRole("button", { name: "You chose Ten-year guarantee" })).toBeTruthy();
});

test("a replaced card is greyed with its buttons off, and the newest one is open", async () => {
  const newer = { ...CARD, id: 8, opening: "Here are 3 plans at 30 seconds." };
  await session([
    LINK,
    said("agent", "", { plan_card: CARD }),
    said("user", "Make them 30 seconds"),
    said("agent", "", { plan_card: newer }),
  ]);

  const open = screen.getByRole("form", { name: "Plan card" });
  expect(screen.getByRole("button", { name: "Replaced by a newer card" })).toBeTruthy();
  expect(within(open).getByRole("button", { name: "Make this ad" })).toHaveProperty(
    "disabled",
    false,
  );
});

test("an idea typed in the box takes the place of a plan and is sent with Make this ad", async () => {
  const posted = await session([LINK, said("agent", "", { plan_card: CARD })]);

  const box = screen.getByRole("textbox", { name: "Or describe your own idea" });
  await userEvent.type(box, "Someone drinking it on the train");

  expect(screen.queryByRole("button", { name: "Hot all morning", pressed: true })).toBeNull();
  await userEvent.click(screen.getByRole("button", { name: "Make this ad" }));
  await waitFor(() => expect(posted).toHaveLength(1));
  expect(posted[0].body).toEqual({ choices: {}, idea: "Someone drinking it on the train" });
  expect(
    await screen.findByRole("button", { name: "You chose Someone drinking it on the train" }),
  ).toBeTruthy();
});

test("with no plan picked and an empty box, Make this ad waits", async () => {
  await session([LINK, said("agent", "", { plan_card: CARD })]);
  const box = screen.getByRole("textbox", { name: "Or describe your own idea" });

  await userEvent.type(box, "x");
  await userEvent.clear(box);

  expect(screen.getByRole("button", { name: "Make this ad" })).toHaveProperty("disabled", true);
  // Picking a plan again is the answer, whatever the box holds.
  await userEvent.type(box, "an idea");
  await userEvent.click(screen.getByRole("button", { name: "Hot all morning" }));
  expect(screen.getByRole("button", { name: "Make this ad" })).toHaveProperty("disabled", false);
});

test("a plain chat answer folds an Ideas card without inventing picks", async () => {
  await session([
    LINK,
    said("agent", "", { plan_card: { ...CARD, buy: "An everyday purchase." } }),
    said("user", "Use an idea of my own instead", { answers_plan_card: 7 }),
  ]);
  expect(screen.getByRole("button", { name: "Answered in the chat" })).toBeTruthy();
  expect(screen.queryByRole("button", { name: "Make this ad" })).toBeNull();
});

test("a rejected answer keeps the card open and can be sent again", async () => {
  const posted = await session([LINK, said("agent", "", { plan_card: CARD })], true);
  const action = screen.getByRole("button", { name: "Make this ad" });
  await userEvent.click(action);
  const alert = await screen.findByRole("alert");
  expect(alert.textContent).toContain("Try answering again.");
  expect(action).toHaveProperty("disabled", false);
  await userEvent.click(action);
  expect(await screen.findByRole("button", { name: "You chose Hot all morning" })).toBeTruthy();
  expect(posted).toHaveLength(2);
  expect(posted[1].body).toEqual(posted[0].body);
});
