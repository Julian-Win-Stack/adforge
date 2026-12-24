import { cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, test, vi } from "vitest";
import { Chat } from "./Chat";
import { PlanCardView } from "./PlanCard";
import { ApiError } from "./api";
import type { CardPlan, Message, PlanCard } from "./api";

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

function idea(title: string, kind: string, seconds: number): CardPlan {
  return {
    kind,
    seconds,
    title,
    built_on: `What ${title} is built on.`,
    opens: `Opens on ${title}.`,
    why: `Why ${title} works.`,
  };
}

/** An older Plan card: one question, one pick. */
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

/** An Ideas card: three ideas and one more question. */
const IDEAS: PlanCard = {
  id: 7,
  opening: "My advice:\n- **Which mug.** The tall one.",
  buy: "A considered buy for someone with a long commute.",
  pick_why: "The commute makes its spill-proof lid easy to understand.",
  questions: [
    {
      key: "plan",
      asks: "Which idea?",
      choices: [
        idea("Hot all morning", "Product demo", 15),
        idea("Fits the cup holder", "Daily routine", 20),
        idea("Ten-year guarantee", "Gift", 25),
      ],
      pick: 0,
    },
    { key: "question_1", asks: "Use voice-over?", choices: ["Yes", "No"], pick: 1 },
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

/** Opens a session whose server holds `messages`, and records what the card posts. */
async function session(messages: Message[], failFirstAnswer = false) {
  const numbered = messages.map((message, index) => ({ ...message, seq: index + 1 }));
  const posted: { url: string; body: unknown }[] = [];
  vi.stubGlobal("fetch", async (url: string, init?: RequestInit) => {
    if (init?.method === "POST" && url.includes("/changes/")) {
      const sent = JSON.parse(String(init.body)) as Record<string, unknown>;
      posted.push({ url, body: sent });
      const asked = said("user", "Change these ideas:", { seq: numbered.length + 1 });
      return Response.json(
        { session: { id: "session-1", name: "Mug" }, message: asked },
        { status: 201 },
      );
    }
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
  await screen.findByText("Make an ad for");
  return posted;
}

const LINK = said("user", "Make an ad for https://shop.example/mug");
const back = () => screen.getByRole("button", { name: "Previous question" });
const next = () => screen.getByRole("button", { name: "Next question" });

const LENGTH_QUESTION = {
  key: "length",
  asks: "How long should the ad be?",
  choices: ["15 seconds", "30 seconds"],
  seconds: [15, 30],
  tradeoffs: [
    "More people watch to the end, and the price shows sooner. Best for one clear moment.",
    "The moment gets room to breathe. It takes longer to make, and more clips means more chances of a flaw.",
  ],
  pick: 0,
} satisfies PlanCard["questions"][number];

test("the answered card shows a length the owner typed outside the offered lengths", async () => {
  await session([
    LINK,
    said("agent", "", {
      plan_card: {
        ...IDEAS,
        questions: [IDEAS.questions[0], LENGTH_QUESTION],
        state: "answered",
        answer: { plan: 0, target_seconds: 45 },
      },
    }),
  ]);

  expect(
    screen.getByRole("button", { name: /You chose Hot all morning · 45 seconds/ }),
  ).toBeTruthy();
});

test(
  "the length step follows the first selected idea and keeps an explicit length",
  { timeout: 15_000 },
  async () => {
    const choices = [
      { ...idea("The first harvest", "Product demo", 15), length_reason: "One moment tells it." },
      { ...idea("A slow weekend", "Gift", 30), length_reason: "The reaction needs a pause." },
      idea("A packed lunch", "Daily routine", 15),
    ];
    const planCard: PlanCard = {
      ...IDEAS,
      questions: [{ key: "plan", asks: "Which idea?", choices, pick: 0 }, LENGTH_QUESTION],
    };
    const posted = await session([LINK, said("agent", "", { plan_card: planCard })]);
    const card = within(screen.getByRole("form", { name: "Ideas card" }));
    const short = () => card.getByRole("radio", { name: "15 seconds" });
    const long = () => card.getByRole("radio", { name: "30 seconds" });
    expect(card.queryByText(/· \d+ s/)).toBeNull();
    await userEvent.click(next());
    expect(within(short()).getByText("Agent's pick")).toBeTruthy();
    expect(card.getByRole("radio", { name: "15 seconds", description: /Agent's pick/ })).toBe(
      short(),
    );
    expect(within(short()).getByText("One moment tells it.")).toBeTruthy();
    expect(within(short()).getByText(/the price shows sooner/)).toBeTruthy();
    expect(within(long()).getByText(/more chances of a flaw/)).toBeTruthy();

    await userEvent.click(back());
    await userEvent.click(card.getByRole("button", { name: "The first harvest" }));
    await userEvent.click(card.getByRole("button", { name: "A slow weekend" }));
    await userEvent.click(next());
    expect(within(long()).getByText("Agent's pick")).toBeTruthy();
    expect(card.getByRole("radio", { name: "30 seconds", description: /Agent's pick/ })).toBe(
      long(),
    );
    expect(within(long()).getByText("The reaction needs a pause.")).toBeTruthy();
    expect(long().getAttribute("aria-checked")).toBe("true");
    await userEvent.click(long());

    await userEvent.click(back());
    await userEvent.click(card.getByRole("button", { name: "A slow weekend" }));
    await userEvent.click(card.getByRole("button", { name: "A packed lunch" }));
    await userEvent.click(next());
    expect(within(short()).getByText("Agent's pick")).toBeTruthy();
    expect(long().getAttribute("aria-checked")).toBe("true");
    await userEvent.click(card.getByRole("button", { name: "Make this ad" }));
    await waitFor(() => expect(posted[0]?.body).toEqual({ choices: { length: 1 }, ideas: [2] }));
  },
);

const NEEDED_LENGTH = {
  key: "length",
  asks: "How long should the ad be?",
  choices: ["The length the idea needs", "15 seconds", "30 seconds"],
  seconds: [null, 15, 30],
  tradeoffs: ["", ...LENGTH_QUESTION.tradeoffs],
  pick: 0,
} satisfies PlanCard["questions"][number];

const NEEDED_IDEAS = [
  { ...idea("The first harvest", "Product demo", 22), length_reason: "Four steps at real speed." },
  { ...idea("A slow weekend", "Gift", 23), length_reason: "One reaction and the after." },
  { ...idea("A packed lunch", "Daily routine", 14), length_reason: "Three quick beats." },
];

function neededCard(extra: Partial<PlanCard> = {}): PlanCard {
  return {
    ...IDEAS,
    questions: [
      { key: "plan", asks: "Which idea?", choices: NEEDED_IDEAS, pick: 0 },
      NEEDED_LENGTH,
    ],
    ...extra,
  };
}

test(
  "the length step offers about 15 and about 30 seconds, the idea's own length picked",
  { timeout: 15_000 },
  async () => {
    const posted = await session([LINK, said("agent", "", { plan_card: neededCard() })]);
    const card = within(screen.getByRole("form", { name: "Ideas card" }));
    const short = () => card.getByRole("radio", { name: "About 15 seconds" });
    const long = () => card.getByRole("radio", { name: "About 30 seconds" });
    const offered = () =>
      card.getAllByRole("radio").map((radio) => radio.getAttribute("aria-label"));
    expect(card.queryByText(/· \d+ s/)).toBeNull();
    await userEvent.click(next());
    expect(offered()).toEqual(["About 15 seconds", "About 30 seconds"]);
    expect(within(short()).getByText("Agent's pick")).toBeTruthy();
    expect(within(short()).getByText("Four steps at real speed.")).toBeTruthy();
    expect(within(short()).getByText(/the price shows sooner/)).toBeTruthy();
    expect(within(long()).getByText(/more chances of a flaw/)).toBeTruthy();
    expect(short().getAttribute("aria-checked")).toBe("true");

    // An idea of 23 seconds or more is about 30 seconds.
    await userEvent.click(back());
    await userEvent.click(card.getByRole("button", { name: "The first harvest" }));
    await userEvent.click(card.getByRole("button", { name: "A slow weekend" }));
    await userEvent.click(next());
    expect(offered()).toEqual(["About 15 seconds", "About 30 seconds"]);
    expect(within(long()).getByText("Agent's pick")).toBeTruthy();
    expect(within(long()).getByText("One reaction and the after.")).toBeTruthy();
    expect(within(long()).getByText(/more chances of a flaw/)).toBeTruthy();
    expect(within(short()).getByText(/the price shows sooner/)).toBeTruthy();
    expect(long().getAttribute("aria-checked")).toBe("true");

    // An idea under 15 seconds is about 15 seconds, so 15 is never offered beside it.
    await userEvent.click(back());
    await userEvent.click(card.getByRole("button", { name: "A slow weekend" }));
    await userEvent.click(card.getByRole("button", { name: "A packed lunch" }));
    await userEvent.click(next());
    expect(offered()).toEqual(["About 15 seconds", "About 30 seconds"]);
    expect(within(short()).getByText("Three quick beats.")).toBeTruthy();

    await userEvent.click(card.getByRole("button", { name: "Make this ad" }));
    await waitFor(() => expect(posted[0]?.body).toEqual({ choices: {}, ideas: [2] }));
  },
);

const NEW_LENGTH = {
  ...NEEDED_LENGTH,
  tradeoffs: [
    "",
    "Gets one message across. More people watch to the end.",
    "Viewers get time to feel something, and the ad can say more.",
  ],
};
const ADDS = "You would also see the basket shared at dinner.";

function addsCard(seconds: number, extra: Partial<PlanCard> = {}): PlanCard {
  const choices = [seconds, 15].map((length, index) => ({
    ...idea(`Idea ${index + 1}`, "Gift", length),
    longer_adds: ADDS,
  }));
  return {
    ...IDEAS,
    questions: [{ key: "plan", asks: "Which idea?", choices, pick: 0 }, NEW_LENGTH],
    ...extra,
  };
}

test.each([
  ["one idea ticked", 15, {}, true],
  ["one idea of 22 seconds ticked", 22, {}, true],
  ["two ideas ticked", 15, { ticked: [0, 1], own_ticks: true }, false],
  ["the owner's own idea beside the tick", 15, { ticked: [0], own_idea: "Add my dog" }, false],
  ["an idea that is about 30 itself", 23, {}, false],
  ["an idea too short to be about 15", 8, {}, false],
])("About 30 says what it adds to this ad only when true: %s", async (_, seconds, extra, says) => {
  await session([LINK, said("agent", "", { plan_card: addsCard(seconds, extra) })]);
  const card = within(screen.getByRole("form", { name: "Ideas card" }));
  await userEvent.click(next());

  const long = card.getByRole("radio", { name: "About 30 seconds" });
  expect(within(long).getByText(NEW_LENGTH.tradeoffs[2])).toBeTruthy();
  expect(long.textContent?.includes(`In this ad: ${ADDS}`)).toBe(says);
  expect(card.queryAllByText("In this ad:")).toHaveLength(says ? 1 : 0);
});

test.each([
  ["one idea", { plan: [0], length: 2 }, 1],
  ["two ideas", { plan: [0, 1], length: 2 }, 0],
  ["one idea and the owner's own", { plan: [0], idea: "Add my dog", length: 2 }, 0],
])(
  "an answered card opened again says what 30 adds only for one idea: %s",
  async (_, answer, shown) => {
    const plan_card = addsCard(15, { state: "answered", answer });
    await session([LINK, said("agent", "", { plan_card })]);
    await userEvent.click(screen.getByRole("button", { name: /You chose/ }));
    await userEvent.click(next());

    expect(screen.getByText(NEW_LENGTH.tradeoffs[2])).toBeTruthy();
    expect(screen.queryAllByText("In this ad:")).toHaveLength(shown);
  },
);

test("a tapped length stays while the ideas change and is sent by its index", async () => {
  const posted = await session([LINK, said("agent", "", { plan_card: neededCard() })]);
  const card = within(screen.getByRole("form", { name: "Ideas card" }));
  await userEvent.click(next());
  await userEvent.click(card.getByRole("radio", { name: "About 30 seconds" }));
  await userEvent.click(back());
  await userEvent.click(card.getByRole("button", { name: "The first harvest" }));
  await userEvent.click(card.getByRole("button", { name: "A packed lunch" }));
  await userEvent.click(next());
  expect(card.getByRole("radio", { name: "About 30 seconds" }).getAttribute("aria-checked")).toBe(
    "true",
  );
  expect(card.getByRole("radio", { name: "About 15 seconds" }).getAttribute("aria-checked")).toBe(
    "false",
  );

  await userEvent.click(card.getByRole("button", { name: "Make this ad" }));
  await waitFor(() => expect(posted[0]?.body).toEqual({ choices: { length: 2 }, ideas: [2] }));
});

test.each([
  [{ plan: [1] }, "About 30 seconds"],
  [{ plan: [2] }, "About 15 seconds"],
  [{ plan: [0], length: 0 }, "About 15 seconds"],
  [{ plan: [0], length: 1 }, "About 15 seconds"],
  [{ plan: [0], length: 2 }, "About 30 seconds"],
  [{ plan: [0], target_seconds: 20 }, "20 seconds"],
])("an answered card says the length it was sent with: %o", async (answer, words) => {
  await session([
    LINK,
    said("agent", "", { plan_card: neededCard({ state: "answered", answer }) }),
  ]);

  expect(screen.getByRole("button", { name: new RegExp(`You chose .* · ${words}$`) })).toBeTruthy();
});

test.each([1, 2, 3])("the Ideas card shows progress for %i questions", async (steps) => {
  const third: PlanCard["questions"][number] = {
    key: "question_2",
    asks: "Show the gift box?",
    choices: ["Yes", "No"],
    pick: 0,
  };
  const planCard = { ...IDEAS, questions: [...IDEAS.questions, third].slice(0, steps) };
  await session([LINK, said("agent", "", { plan_card: planCard })]);
  const card = within(screen.getByRole("form", { name: "Ideas card" }));

  if (steps === 1) {
    expect(card.queryByTestId("question-progress")).toBeNull();
    expect(card.getByText(/· 20 s/)).toBeTruthy();
    return;
  }

  const progress = card.getByTestId("question-progress");
  expect(progress.getAttribute("aria-hidden")).toBe("true");
  const filled = () => [...progress.children].map((bar) => bar.getAttribute("data-filled"));
  for (let active = 1; active <= steps; active++) {
    const count = card.getByText(`Question ${active} of ${steps}`);
    expect(count.getAttribute("aria-live")).toBe("polite");
    expect(count.getAttribute("aria-atomic")).toBe("true");
    expect(filled()).toEqual(Array.from({ length: steps }, (_, index) => String(index < active)));
    if (active < steps) await userEvent.click(next());
  }
  await userEvent.click(back());
  expect(filled()).toEqual(Array.from({ length: steps }, (_, index) => String(index < steps - 1)));
});

test("the opening is agent text above the card, with no grey block after it", async () => {
  await session([LINK, said("agent", "", { plan_card: IDEAS })]);

  const card = screen.getByRole("form", { name: "Ideas card" });
  const opening = screen.getByText("Which mug.");
  expect(opening.tagName).toBe("STRONG");
  expect(card.contains(opening)).toBe(false);
  expect(opening.closest(".prose")?.getAttribute("data-passage-text")).toBe(IDEAS.opening);
  expect(screen.queryByText(IDEAS.buy!)).toBeNull();
  expect(within(card).getAllByText(IDEAS.pick_why!)).toHaveLength(1);
});

test("private idea details leave the card's visible text unchanged", async () => {
  await session([LINK, said("agent", "", { plan_card: IDEAS })]);
  const original = screen.getByRole("form", { name: "Ideas card" }).textContent;
  cleanup();

  const privateDetails = {
    who_is_on_screen: "Two friends pass a gift quietly.",
    spoken_lines: 0,
  };
  const planCard: PlanCard = {
    ...IDEAS,
    questions: IDEAS.questions.map((question) =>
      question.key === "plan"
        ? {
            ...question,
            choices: question.choices.map((choice) => ({ ...choice, ...privateDetails })),
          }
        : question,
    ),
  };
  await session([LINK, said("agent", "", { plan_card: planCard })]);

  expect(screen.getByRole("form", { name: "Ideas card" }).textContent).toBe(original);
});

test("the Ideas card steps through its questions and keeps every tick", async () => {
  const posted = await session([LINK, said("agent", "", { plan_card: IDEAS })]);
  const card = screen.getByRole("form", { name: "Ideas card" });

  expect(within(card).getByText("Question 1 of 2")).toBeTruthy();
  expect(within(card).getByText("Which ideas should I make?")).toBeTruthy();
  expect(within(card).getByText("Pick one or more.")).toBeTruthy();
  expect(back()).toHaveProperty("disabled", true);
  expect(next()).toHaveProperty("disabled", false);
  expect(within(card).queryByRole("radiogroup")).toBeNull();
  expect(within(card).queryByRole("button", { name: "Make all 3" })).toBeNull();
  expect(within(card).getByRole("button", { name: "Hot all morning", pressed: true })).toBeTruthy();
  await userEvent.click(within(card).getByRole("button", { name: "Ten-year guarantee" }));
  expect(within(card).getByRole("button", { name: "Next" })).toBeTruthy();

  await userEvent.click(next());
  expect(within(card).getByText("Question 2 of 2")).toBeTruthy();
  expect(next()).toHaveProperty("disabled", true);
  const voice = within(card).getByRole("radiogroup", { name: "Use voice-over?" });
  expect(within(voice).getByRole("radio", { name: "No", checked: true })).toBeTruthy();
  expect(within(voice).getAllByText("Agent's pick")).toHaveLength(1);
  await userEvent.click(within(voice).getByRole("radio", { name: "Yes" }));
  expect(within(voice).getByRole("radio", { name: "No", checked: false })).toBeTruthy();
  expect(within(card).queryByText("Pick one or more.")).toBeNull();

  await userEvent.click(back());
  expect(within(card).getByText("Question 1 of 2")).toBeTruthy();
  expect(
    within(card)
      .getAllByRole("button", { pressed: true })
      .map((row) => row.getAttribute("aria-label")),
  ).toEqual(["Hot all morning", "Ten-year guarantee"]);
  await userEvent.click(within(card).getByRole("button", { name: "Next" }));
  expect(within(card).getByRole("radio", { name: "Yes", checked: true })).toBeTruthy();
  await userEvent.click(within(card).getByRole("button", { name: "Make 2 ads" }));

  await waitFor(() => expect(posted).toHaveLength(1));
  expect(posted[0].body).toEqual({ choices: { question_1: 0 }, ideas: [0, 2] });
  const folded = await screen.findByRole("button", {
    name: "You chose Hot all morning · Ten-year guarantee · Yes",
    expanded: false,
  });

  await userEvent.click(folded);
  expect(folded.getAttribute("aria-expanded")).toBe("true");
  expect(within(card).getByText("Question 1 of 2")).toBeTruthy();
  expect(within(card).queryByRole("button", { name: "Hot all morning" })).toBeNull();
  expect(within(card).queryByRole("button", { name: /^Make|^Next$/ })).toBeNull();
  await userEvent.click(next());
  expect(within(card).getByText("Use voice-over?")).toBeTruthy();
  expect(within(card).queryByRole("radio")).toBeNull();
  await userEvent.click(folded);
  expect(folded.getAttribute("aria-expanded")).toBe("false");
});

test("an idea's row shows its title, kind and seconds and opening; only the pick says why", async () => {
  const difference = "A cut from the presenter to the mug replaces the split screen.";
  const card: PlanCard = {
    ...IDEAS,
    questions: [
      {
        key: "plan",
        asks: "Which idea?",
        choices: [
          { ...idea("Follow your video", "Product demo", 15), different_from_video: difference },
          { ...idea("On the way to work", "Daily routine", 20), different_from_video: "" },
          idea("A quiet morning", "Gift", 15),
        ],
        pick: 0,
      },
    ],
  };
  await session([LINK, said("agent", "", { plan_card: card })]);
  const form = screen.getByRole("form", { name: "Ideas card" });

  const rows = within(form).getAllByRole("button", { pressed: false });
  expect(rows.map((row) => row.getAttribute("aria-label"))).toEqual([
    "On the way to work",
    "A quiet morning",
  ]);
  const pick = within(form).getByRole("button", { name: "Follow your video", pressed: true });
  expect(within(pick).getByText("Agent's pick")).toBeTruthy();
  expect(within(pick).getByText(IDEAS.pick_why!)).toBeTruthy();
  expect(within(pick).getByText("Different from your video")).toBeTruthy();
  expect(within(pick).getByText(difference).getAttribute("data-passage-text")).toBe(difference);
  expect(within(rows[1]).getByText((_, node) => node?.textContent === "Gift · 15 s")).toBeTruthy();
  expect(within(rows[1]).getByText("Opens on A quiet morning.")).toBeTruthy();
  expect(within(rows[1]).queryByText("Agent's pick")).toBeNull();
  expect(within(rows[1]).queryByText("Why A quiet morning works.")).toBeNull();
  expect(within(rows[0]).queryByText("Different from your video")).toBeNull();
  expect(within(form).queryByText(/is built on/)).toBeNull();
  expect(within(form).queryByText(/Question \d of/)).toBeNull();
  expect(screen.queryByRole("button", { name: "Next question" })).toBeNull();
  expect(within(form).getByRole("button", { name: "Make this ad" })).toBeTruthy();
});

test("Next and Make wait while no idea is ticked and nothing is typed", async () => {
  await session([LINK, said("agent", "", { plan_card: IDEAS })]);
  const card = screen.getByRole("form", { name: "Ideas card" });

  await userEvent.click(within(card).getByRole("button", { name: "Hot all morning" }));
  expect(within(card).getByRole("button", { name: "Next" })).toHaveProperty("disabled", true);
  await userEvent.click(next());
  expect(within(card).getByRole("button", { name: "Make this ad" })).toHaveProperty(
    "disabled",
    true,
  );
  await userEvent.click(back());
  const box = within(card).getByRole("textbox", { name: "Or describe your own idea" });
  await userEvent.type(box, "A mug on a train{Enter}");
  expect(within(card).getByText("Question 2 of 2")).toBeTruthy();
  expect(within(card).getByRole("button", { name: "Make this ad" })).toHaveProperty(
    "disabled",
    false,
  );
});

test("by keyboard the arrows, rows and main button are reached, and Space ticks a row", async () => {
  const posted = await session([LINK, said("agent", "", { plan_card: IDEAS })]);
  const card = screen.getByRole("form", { name: "Ideas card" });

  within(card).getByRole("button", { name: "Hot all morning" }).focus();
  await userEvent.keyboard(" ");
  await userEvent.tab();
  expect(document.activeElement?.getAttribute("aria-label")).toBe("Fits the cup holder");
  await userEvent.keyboard("{Enter}");
  await userEvent.tab({ shift: true });
  await userEvent.tab({ shift: true });
  expect(document.activeElement).toBe(next());
  await userEvent.keyboard("{Enter}");
  const yes = within(card).getByRole("radio", { name: "Yes" });
  yes.focus();
  await userEvent.keyboard(" ");
  expect(yes.getAttribute("aria-checked")).toBe("true");
  await userEvent.tab();
  await userEvent.tab();
  expect(document.activeElement).toBe(
    within(card).getByRole("textbox", { name: "Or type your answer" }),
  );
  await userEvent.tab();
  expect(document.activeElement).toBe(within(card).getByRole("button", { name: "Make this ad" }));
  await userEvent.keyboard("{Enter}");

  await waitFor(() => expect(posted).toHaveLength(1));
  expect(posted[0].body).toEqual({ choices: { question_1: 0 }, ideas: [1] });
});

test("an older Plan card takes one pick and sends it with Make this ad", async () => {
  const posted = await session([LINK, said("agent", "", { plan_card: CARD })]);
  const card = screen.getByRole("form", { name: "Plan card" });

  expect(screen.getByText(CARD.opening)).toBeTruthy();
  expect(within(card).getByText("Which idea should I make?")).toBeTruthy();
  expect(within(card).queryByText("Pick one or more.")).toBeNull();
  expect(within(card).queryByText(/Question \d of/)).toBeNull();
  expect(
    within(card).getByText((_, node) => node?.textContent === "Person talking · 25 s"),
  ).toBeTruthy();
  expect(within(card).getAllByText("Agent's pick")).toHaveLength(1);
  expect(within(card).getByText("Want 30 seconds? Say so in the chat.")).toBeTruthy();
  expect(document.body.textContent?.toLowerCase()).not.toContain("hero");

  await userEvent.click(within(card).getByRole("button", { name: "Fits the cup holder" }));
  expect(
    within(card).getByRole("button", { name: "Hot all morning", pressed: false }),
  ).toBeTruthy();
  await userEvent.click(within(card).getByRole("button", { name: "Make this ad" }));

  await waitFor(() => expect(posted).toHaveLength(1));
  expect(posted[0].url).toBe("/api/sessions/session-1/plan-cards/7/answer/");
  expect(posted[0].body).toEqual({ choices: { plan: 1 } });
  await screen.findByText("Which plan? “Fits the cup holder” (Person talking, 20 s)");
  expect(screen.queryByRole("button", { name: "Make this ad" })).toBeNull();
  expect(screen.getByRole("button", { name: "You chose Fits the cup holder" })).toBeTruthy();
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

test("a replaced card folds to one grey line, and the newest one is open", async () => {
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

test("a card the app closed once ads started being made folds and can't be sent", async () => {
  await session([LINK, said("agent", "", { plan_card: { ...CARD, state: "replaced" } })]);

  expect(
    screen.getByRole("button", { name: "Closed because your ads are being made" }),
  ).toBeTruthy();
  expect(screen.queryByRole("button", { name: "Make this ad" })).toBeNull();
});

test("an idea typed in the box takes the place of a pick and is sent with Make this ad", async () => {
  const posted = await session([LINK, said("agent", "", { plan_card: CARD })]);

  const box = screen.getByRole("textbox", { name: "Or describe your own idea" });
  await userEvent.type(box, "Someone drinking it on the train");

  expect(screen.queryByRole("button", { name: "Hot all morning", pressed: true })).toBeNull();
  await userEvent.type(box, "{Enter}");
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
  expect((box as HTMLTextAreaElement).value).toBe("");
});

test("a plain chat answer folds an Ideas card without inventing picks", async () => {
  await session([
    LINK,
    said("agent", "", { plan_card: IDEAS }),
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

test("a tapped About 30 on an idea that is about 30 makes the idea at its own length", async () => {
  const posted = await session([LINK, said("agent", "", { plan_card: neededCard() })]);
  const card = within(screen.getByRole("form", { name: "Ideas card" }));
  await userEvent.click(next());
  await userEvent.click(card.getByRole("radio", { name: "About 30 seconds" }));
  await userEvent.click(back());
  await userEvent.click(card.getByRole("button", { name: "The first harvest" }));
  await userEvent.click(card.getByRole("button", { name: "A slow weekend" }));
  await userEvent.click(next());
  expect(card.getAllByRole("radio")).toHaveLength(2);
  expect(card.getByRole("radio", { name: "About 30 seconds" }).getAttribute("aria-checked")).toBe(
    "true",
  );

  await userEvent.click(card.getByRole("button", { name: "Make this ad" }));
  await waitFor(() => expect(posted[0]?.body).toEqual({ choices: {}, ideas: [1] }));
});

test.each([
  [8, ["About 8 seconds", "About 15 seconds", "About 30 seconds"]],
  [12, ["About 15 seconds", "About 30 seconds"]],
  [33, ["About 15 seconds", "About 30 seconds"]],
  [45, ["About 15 seconds", "About 30 seconds", "About 45 seconds"]],
])(
  "an idea of %i seconds is offered as about 15 or 30 only within 3 seconds of them",
  async (seconds, offered) => {
    const planCard = neededCard();
    const own = { ...idea("A long walk", "Gift", seconds), length_reason: "Its own steps." };
    planCard.questions = [
      { key: "plan", asks: "Which idea?", choices: [own], pick: 0 },
      NEEDED_LENGTH,
    ];
    await session([LINK, said("agent", "", { plan_card: planCard })]);
    const card = within(screen.getByRole("form", { name: "Ideas card" }));
    await userEvent.click(next());

    const radios = card.getAllByRole("radio");
    expect(radios.map((radio) => radio.getAttribute("aria-label"))).toEqual(offered);
    const pick = card.getByRole("radio", { description: /Agent's pick/ });
    expect(pick.getAttribute("aria-label")).toBe(
      offered.includes(`About ${seconds} seconds`)
        ? `About ${seconds} seconds`
        : seconds < 23
          ? "About 15 seconds"
          : "About 30 seconds",
    );
  },
);

const SCARF: CardPlan = {
  ...idea("A father gives it to his daughter", "Gift moment", 15),
  opens: "A father wraps the scarf around his daughter, and she pulls it close on the train.",
  facts: ["Father and daughter, faces shown", "No talking", "2 shots"],
  sells: "a gift that keeps her warm",
  shots: [
    { shows: "Dad lifts the scarf out of a gift box on the bench." },
    { shows: "He wraps it around his daughter's neck and tucks the end in." },
  ],
};

function wholeAdCard(more: Partial<PlanCard> = {}): PlanCard {
  return {
    ...IDEAS,
    pick_why: "A gift from a parent is why most people buy it.",
    questions: [
      {
        key: "plan",
        asks: "Which idea?",
        choices: [SCARF, idea("First frost", "Daily routine", 20), { ...SCARF, title: "Third" }],
        pick: 0,
      },
    ],
    ...more,
  };
}

test("each idea shows its name, the whole ad, a facts line and what it sells; no feeling or kind", async () => {
  await session([LINK, said("agent", "", { plan_card: wholeAdCard() })]);
  const card = within(screen.getByRole("form", { name: "Ideas card" }));
  const row = within(card.getByRole("button", { name: SCARF.title }));

  expect(row.getByText(SCARF.opens)).toBeTruthy();
  expect(
    row.getByText("Father and daughter, faces shown · No talking · 2 shots · about 15 s"),
  ).toBeTruthy();
  expect(
    row.getByText((_, node) => node?.textContent === "Sells: a gift that keeps her warm"),
  ).toBeTruthy();
  expect(row.getByText("Agent's pick")).toBeTruthy();
  expect(row.getByText("My pick:")).toBeTruthy();
  expect(row.getByText("A gift from a parent is why most people buy it.")).toBeTruthy();
  expect(row.queryByText("Gift moment", { exact: false })).toBeNull();
  expect(row.queryByText("Feeling:")).toBeNull();

  const third = within(card.getByRole("button", { name: "Third" }));
  expect(third.queryByText("A gift from a parent is why most people buy it.")).toBeNull();

  const older = within(card.getByRole("button", { name: "First frost" }));
  expect(older.getByText("Opens on First frost.")).toBeTruthy();
  expect(older.getByText((_, node) => node?.textContent === "Daily routine · 20 s")).toBeTruthy();
  expect(older.queryByRole("button", { name: /shots/ })).toBeNull();
});

test("the facts line leaves out the length when the card asks it", async () => {
  await session([
    LINK,
    said("agent", "", {
      plan_card: wholeAdCard({
        questions: [{ ...wholeAdCard().questions[0] }, LENGTH_QUESTION],
      }),
    }),
  ]);
  const row = within(screen.getByRole("button", { name: SCARF.title }));

  expect(row.getByText("Father and daughter, faces shown · No talking · 2 shots")).toBeTruthy();
});

test("the shots open and close behind their own button, which never ticks the idea", async () => {
  const posted = await session([LINK, said("agent", "", { plan_card: wholeAdCard() })]);
  const card = within(screen.getByRole("form", { name: "Ideas card" }));
  const third = card.getByRole("button", { name: "Third", pressed: false });
  expect(within(third).queryByRole("list", { name: "Shots" })).toBeNull();

  const open = within(third).getByRole("button", { name: "See the 2 shots" });
  expect(open.getAttribute("aria-expanded")).toBe("false");
  await userEvent.click(open);

  const shots = within(within(third).getByRole("list", { name: "Shots" }));
  expect(shots.getAllByRole("listitem").map((item) => item.textContent)).toEqual([
    "1.Dad lifts the scarf out of a gift box on the bench.",
    "2.He wraps it around his daughter's neck and tucks the end in.",
  ]);
  const hide = within(third).getByRole("button", { name: "Hide the shots" });
  expect(hide.getAttribute("aria-expanded")).toBe("true");
  expect(third.getAttribute("aria-pressed")).toBe("false");

  hide.focus();
  await userEvent.keyboard("{Enter}");
  expect(within(third).queryByRole("list", { name: "Shots" })).toBeNull();
  expect(third.getAttribute("aria-pressed")).toBe("false");
  expect(posted).toEqual([]);

  await userEvent.click(third);
  expect(third.getAttribute("aria-pressed")).toBe("true");
});

test("an answered card still opens an idea's shots", async () => {
  const answered = wholeAdCard({ state: "answered", answer: { plan: [0] } });
  await session([LINK, said("agent", "", { plan_card: answered })]);
  await userEvent.click(screen.getByRole("button", { name: /You chose/ }));

  await userEvent.click(screen.getAllByRole("button", { name: "See the 2 shots" })[0]);

  expect(screen.getByRole("list", { name: "Shots" })).toBeTruthy();
});

test("an older whole-ad idea without a facts line shows its shots behind the button", async () => {
  const older: CardPlan = { ...SCARF, facts: undefined, sells: undefined };
  await session([
    LINK,
    said("agent", "", {
      plan_card: wholeAdCard({
        questions: [{ key: "plan", asks: "Which idea?", choices: [older], pick: 0 }],
      }),
    }),
  ]);
  const row = within(screen.getByRole("button", { name: SCARF.title }));

  expect(row.getByText(SCARF.opens)).toBeTruthy();
  expect(row.queryByText(/Sells:/)).toBeNull();
  expect(row.queryByText(/ · /)).toBeNull();
  expect(row.getByRole("button", { name: "See the 2 shots" })).toBeTruthy();
});

test("a change note on an idea switches the main button to update the ideas and sends only notes", async () => {
  const posted = await session([LINK, said("agent", "", { plan_card: wholeAdCard() })]);
  const card = within(screen.getByRole("form", { name: "Ideas card" }));
  const frost = card.getByRole("button", { name: "Third", pressed: false });

  await userEvent.click(within(frost).getByRole("button", { name: "Change this idea" }));
  const box = within(frost).getByRole("textbox", { name: "What should change in this idea?" });
  expect(
    within(frost).getByText("Only this idea is rewritten. The others stay word for word."),
  ).toBeTruthy();
  expect(frost.getAttribute("aria-pressed")).toBe("false");
  await userEvent.type(box, "Make it at night. ");
  expect(frost.getAttribute("aria-pressed")).toBe("false");

  expect(card.getByText("Nothing is made yet.")).toBeTruthy();
  await userEvent.click(card.getByRole("button", { name: "Update the ideas" }));

  expect(posted).toEqual([
    {
      url: "/api/sessions/session-1/plan-cards/7/changes/",
      body: {
        notes: { "2": "Make it at night. " },
        ideas: [0],
        choices: {},
        answered: [],
        own_ticks: false,
      },
    },
  ]);
  // The card folds while the agent rewrites; under the fold the note is sent and cleared.
  expect(
    screen.getByText("The agent is working on your message. Your ideas come back when it's done."),
  ).toBeTruthy();
  expect(within(frost).queryByRole("textbox", { hidden: true })).toBeNull();
  expect(card.getByRole("button", { name: "Make this ad", hidden: true })).toBeTruthy();
});

test("a change box opens and closes, and a blank note keeps the card's own button", async () => {
  await session([LINK, said("agent", "", { plan_card: wholeAdCard() })]);
  const row = within(screen.getByRole("button", { name: "Third", pressed: false }));

  await userEvent.click(row.getByRole("button", { name: "Change this idea" }));
  await userEvent.type(row.getByRole("textbox"), "   ");
  expect(screen.getByRole("button", { name: "Make this ad" })).toBeTruthy();
  await userEvent.click(row.getByRole("button", { name: "Don't change" }));

  expect(row.queryByRole("textbox")).toBeNull();
});

test("a rewritten idea is marked Changed and the owner's ticks come back", async () => {
  const changed = wholeAdCard({ ticked: [2] });
  const plans = changed.questions[0];
  if (plans.key === "plan") plans.choices[1] = { ...SCARF, title: "Rewritten", changed: true };
  await session([LINK, said("agent", "", { plan_card: changed })]);
  const card = within(screen.getByRole("form", { name: "Ideas card" }));

  expect(within(card.getByRole("button", { name: "Rewritten" })).getByText("Changed")).toBeTruthy();
  expect(card.getByRole("button", { name: "Third" }).getAttribute("aria-pressed")).toBe("true");
  expect(card.getByRole("button", { name: SCARF.title }).getAttribute("aria-pressed")).toBe(
    "false",
  );
});

test("an answered card opens no change box, and its made idea offers no change", async () => {
  await session([
    LINK,
    said("agent", "", { plan_card: wholeAdCard({ state: "answered", answer: { plan: [0] } }) }),
  ]);
  await userEvent.click(screen.getByRole("button", { name: /You chose/ }));

  expect(screen.queryByRole("textbox", { name: "What should change in this idea?" })).toBeNull();
  const card = within(screen.getByRole("form", { name: "Ideas card" }));
  const made = card.getByText(SCARF.title).closest(".plan-card-row") as HTMLElement;
  expect(within(made).queryByRole("button", { name: "Change this idea" })).toBeNull();
});

test("on an Ideas card the own idea is kept beside the ticks and both are sent", async () => {
  const posted = await session([LINK, said("agent", "", { plan_card: wholeAdCard() })]);
  const card = within(screen.getByRole("form", { name: "Ideas card" }));
  const box = card.getByRole("textbox", { name: "Or describe your own idea" });

  await userEvent.click(card.getByRole("button", { name: "Third" }));
  await userEvent.type(box, "A mug on a train");
  expect(card.getByRole("button", { name: SCARF.title }).getAttribute("aria-pressed")).toBe("true");
  expect(card.getByRole("button", { name: "Third" }).getAttribute("aria-pressed")).toBe("true");
  await userEvent.click(card.getByRole("button", { name: "First frost" }));
  await userEvent.click(card.getByRole("button", { name: "First frost" }));
  expect((box as HTMLTextAreaElement).value).toBe("A mug on a train");

  await userEvent.click(card.getByRole("button", { name: "Make 2 ads" }));
  await waitFor(() => expect(posted).toHaveLength(1));
  expect(posted[0].body).toEqual({ choices: {}, ideas: [0, 2], idea: "A mug on a train" });
});

test("typing over the agent's pick alone unticks it once, so the own idea is sent alone", async () => {
  const posted = await session([LINK, said("agent", "", { plan_card: wholeAdCard() })]);
  const card = within(screen.getByRole("form", { name: "Ideas card" }));
  const box = card.getByRole("textbox", { name: "Or describe your own idea" });

  await userEvent.type(box, "A mug on a train");
  expect(card.getByRole("button", { name: SCARF.title }).getAttribute("aria-pressed")).toBe(
    "false",
  );
  await userEvent.click(card.getByRole("button", { name: "Make this ad" }));
  await waitFor(() => expect(posted).toHaveLength(1));
  expect(posted[0].body).toEqual({ choices: {}, idea: "A mug on a train" });
});

test("change notes carry the own idea, and the new card brings it back", async () => {
  const posted = await session([LINK, said("agent", "", { plan_card: wholeAdCard() })]);
  const card = within(screen.getByRole("form", { name: "Ideas card" }));
  await userEvent.type(
    card.getByRole("textbox", { name: "Or describe your own idea" }),
    "A mug on a train",
  );
  const third = card.getByRole("button", { name: "Third", pressed: false });
  await userEvent.click(within(third).getByRole("button", { name: "Change this idea" }));
  await userEvent.type(within(third).getByRole("textbox"), "At night");
  await userEvent.click(card.getByRole("button", { name: "Update the ideas" }));

  expect(posted[0].body).toEqual({
    notes: { "2": "At night" },
    ideas: [],
    idea: "A mug on a train",
    choices: {},
    answered: [],
    own_ticks: true,
  });
});

test("a card made after change notes shows the owner's own idea again", async () => {
  await session([
    LINK,
    said("agent", "", { plan_card: wholeAdCard({ ticked: [1], own_idea: "A mug on a train" }) }),
  ]);
  const card = within(screen.getByRole("form", { name: "Ideas card" }));

  expect(
    (card.getByRole("textbox", { name: "Or describe your own idea" }) as HTMLTextAreaElement).value,
  ).toBe("A mug on a train");
  expect(card.getByRole("button", { name: "Make this ad" })).toBeTruthy();
  expect(card.getByRole("button", { name: "First frost" }).getAttribute("aria-pressed")).toBe(
    "true",
  );
});

test("an answered card with ticks and an own idea names both", async () => {
  await session([
    LINK,
    said("agent", "", {
      plan_card: wholeAdCard({
        state: "answered",
        answer: { plan: [0], idea: "A mug on a train" },
      }),
    }),
  ]);

  expect(
    screen.getByRole("button", {
      name: `You chose ${SCARF.title} · A mug on a train · 1 more idea you can still make`,
    }),
  ).toBeTruthy();
});

const HAND = {
  key: "question_1",
  asks: "Show a hand?",
  choices: ["Yes", "No"],
  pick: 0,
} satisfies PlanCard["questions"][number];

function askingCard(more: Partial<PlanCard> = {}): PlanCard {
  return wholeAdCard({
    questions: [wholeAdCard().questions[0], LENGTH_QUESTION, HAND],
    ...more,
  });
}

test("each question after the ideas has a box; typing clears its tick and a tick clears the text", async () => {
  const posted = await session([LINK, said("agent", "", { plan_card: askingCard() })]);
  const card = within(screen.getByRole("form", { name: "Ideas card" }));
  expect(card.queryByRole("textbox", { name: "Or type your answer" })).toBeNull();

  await userEvent.click(card.getByRole("button", { name: "Next" }));
  const length = card.getByRole("textbox", { name: "Or type your answer" });
  expect(card.getByRole("radio", { name: "15 seconds" }).getAttribute("aria-checked")).toBe("true");
  await userEvent.type(length, "Make it 20 seconds");
  expect(card.getByRole("radio", { name: "15 seconds" }).getAttribute("aria-checked")).toBe(
    "false",
  );

  await userEvent.click(card.getByRole("button", { name: "Next question" }));
  const hand = card.getByRole("textbox", { name: "Or type your answer" });
  await userEvent.type(hand, "Only a wrist");
  await userEvent.click(card.getByRole("radio", { name: "No" }));
  expect((hand as HTMLTextAreaElement).value).toBe("");
  await userEvent.type(hand, "Only a wrist");

  await userEvent.click(card.getByRole("button", { name: "Make this ad" }));
  await waitFor(() => expect(posted).toHaveLength(1));
  expect(posted[0].body).toEqual({
    choices: {},
    ideas: [0],
    answers: { length: "Make it 20 seconds", question_1: "Only a wrist" },
  });
});

test("an own idea alone goes with the typed answers", async () => {
  const posted = await session([LINK, said("agent", "", { plan_card: askingCard() })]);
  const card = within(screen.getByRole("form", { name: "Ideas card" }));

  await userEvent.type(
    card.getByRole("textbox", { name: "Or describe your own idea" }),
    "A mug on a train",
  );
  await userEvent.click(card.getByRole("button", { name: "Next" }));
  await userEvent.type(card.getByRole("textbox", { name: "Or type your answer" }), "20 s");
  await userEvent.click(card.getByRole("button", { name: "Next question" }));
  await userEvent.click(card.getByRole("button", { name: "Make this ad" }));

  await waitFor(() => expect(posted).toHaveLength(1));
  expect(posted[0].body).toEqual({
    choices: { question_1: 0 },
    idea: "A mug on a train",
    answers: { length: "20 s" },
  });
});

test("an answered card shows a typed answer in the owner's words", async () => {
  await session([
    LINK,
    said("agent", "", {
      plan_card: askingCard({
        state: "answered",
        answer: { plan: [0], length: 0, typed: { question_1: "Only a wrist" } },
      }),
    }),
  ]);

  expect(
    screen.getByRole("button", {
      name: `You chose ${SCARF.title} · 15 seconds · Only a wrist · 1 more idea you can still make`,
    }),
  ).toBeTruthy();
});

test("typed answers go with change notes and come back on the new card", async () => {
  const posted = await session([
    LINK,
    said("agent", "", { plan_card: askingCard({ typed: { length: "20 s" } }) }),
  ]);
  const card = within(screen.getByRole("form", { name: "Ideas card" }));
  const third = card.getByRole("button", { name: "Third", pressed: false });
  await userEvent.click(within(third).getByRole("button", { name: "Change this idea" }));
  await userEvent.type(within(third).getByRole("textbox"), "At night");
  await userEvent.click(card.getByRole("button", { name: "Update the ideas" }));

  expect(posted[0].body).toEqual({
    notes: { "2": "At night" },
    ideas: [0],
    answers: { length: "20 s" },
    choices: { question_1: 0 },
    // A typed answer, also one restored from an older draft, counts as answered.
    answered: ["length"],
    own_ticks: false,
  });
});

test("Update the ideas sends the tapped choices, the questions answered and whose ticks they are", async () => {
  const posted = await session([LINK, said("agent", "", { plan_card: askingCard() })]);
  const card = within(screen.getByRole("form", { name: "Ideas card" }));

  await userEvent.click(card.getByRole("button", { name: "Next" }));
  // Passed with Next without a tap: still answered.
  await userEvent.click(card.getByRole("button", { name: "Next" }));
  await userEvent.click(card.getByRole("radio", { name: "No" }));
  await userEvent.click(card.getByRole("button", { name: "Previous question" }));
  await userEvent.click(card.getByRole("button", { name: "Previous question" }));
  const third = card.getByRole("button", { name: "Third", pressed: false });
  await userEvent.click(within(third).getByRole("button", { name: "Change this idea" }));
  await userEvent.type(within(third).getByRole("textbox"), "At night");
  await userEvent.click(card.getByRole("button", { name: "Update the ideas" }));

  expect(posted[0].body).toEqual({
    notes: { "2": "At night" },
    ideas: [0],
    choices: { question_1: 1 },
    answered: ["length", "question_1"],
    own_ticks: false,
  });
});

/** The card that comes back after the owner asked to change idea 2. */
function cameBack(more: Partial<PlanCard> = {}): PlanCard {
  const card = askingCard({ ticked: [1], own_ticks: true, ...more });
  const plans = card.questions[0];
  if (plans.key === "plan") {
    plans.choices[1] = {
      ...SCARF,
      title: "Rewritten",
      opens: "A walk at night.",
      changed: true,
    };
  }
  return card;
}

test("the card that comes back shows the changed idea in full and the others on one line", async () => {
  await session([LINK, said("agent", "", { plan_card: cameBack() })]);
  const card = within(screen.getByRole("form", { name: "Ideas card" }));

  const rewritten = within(card.getByRole("button", { name: "Rewritten" }));
  expect(rewritten.getByText("A walk at night.")).toBeTruthy();
  expect(rewritten.getByRole("button", { name: "Change this idea" })).toBeTruthy();
  const scarf = card.getByRole("button", { name: SCARF.title });
  expect(within(scarf).getByText("Agent's pick")).toBeTruthy();
  expect(within(scarf).queryByText(SCARF.opens)).toBeNull();
  expect(within(scarf).queryByRole("button", { name: "Change this idea" })).toBeNull();
  expect(scarf.getAttribute("aria-pressed")).toBe("false");

  await userEvent.click(scarf);
  expect(scarf.getAttribute("aria-pressed")).toBe("true");
  await userEvent.click(within(scarf).getByRole("button", { name: "Show" }));
  expect(within(scarf).getByText(SCARF.opens)).toBeTruthy();
  expect(within(scarf).getByRole("button", { name: "Change this idea" })).toBeTruthy();
  expect(scarf.getAttribute("aria-pressed")).toBe("true");
  await userEvent.click(within(scarf).getByRole("button", { name: "Hide" }));
  expect(within(scarf).queryByText(SCARF.opens)).toBeNull();
});

test("with every question answered before, the card has one step and sends the kept answers", async () => {
  const posted = await session([
    LINK,
    said("agent", "", {
      plan_card: cameBack({
        chosen: { length: 1, question_1: 1 },
        answered: ["length", "question_1"],
        typed: {},
      }),
    }),
  ]);
  const card = within(screen.getByRole("form", { name: "Ideas card" }));

  expect(card.queryByText(/Question 1 of/)).toBeNull();
  expect(card.getByText("Your answers are kept: 30 seconds · No")).toBeTruthy();
  await userEvent.click(card.getByRole("button", { name: "Make this ad" }));

  await waitFor(() => expect(posted).toHaveLength(1));
  expect(posted[0].body).toEqual({ choices: { length: 1, question_1: 1 }, ideas: [1] });
});

test("a kept typed answer is listed in the owner's words and sent as typed", async () => {
  const posted = await session([
    LINK,
    said("agent", "", {
      plan_card: cameBack({
        chosen: {},
        answered: ["length", "question_1"],
        typed: { question_1: "Only a wrist" },
      }),
    }),
  ]);
  const card = within(screen.getByRole("form", { name: "Ideas card" }));

  expect(card.getByText("Your answers are kept: 15 seconds · Only a wrist")).toBeTruthy();
  await userEvent.click(card.getByRole("button", { name: "Make this ad" }));

  await waitFor(() => expect(posted).toHaveLength(1));
  expect(posted[0].body).toEqual({
    choices: { length: 0 },
    ideas: [1],
    answers: { question_1: "Only a wrist" },
  });
});

test("with one of two questions answered before, the card asks only the other", async () => {
  await session([
    LINK,
    said("agent", "", {
      plan_card: cameBack({ chosen: { question_1: 1 }, answered: ["question_1"] }),
    }),
  ]);
  const card = within(screen.getByRole("form", { name: "Ideas card" }));

  expect(card.getByText("Question 1 of 2")).toBeTruthy();
  expect(card.getByText("Your answers are kept: No")).toBeTruthy();
  await userEvent.click(card.getByRole("button", { name: "Next" }));
  expect(card.getByText("How long should the ad be?")).toBeTruthy();
  expect(card.getByRole("button", { name: "Make this ad" })).toBeTruthy();
});

test("a card without a rewritten idea, or one opened to read, asks every question", async () => {
  const draft = { chosen: { question_1: 1 }, answered: ["length", "question_1"] };
  const onAnswer = async () => {};
  render(<PlanCardView card={askingCard(draft)} state="open" answer={null} onAnswer={onAnswer} />);
  expect(screen.getByText("Question 1 of 3")).toBeTruthy();
  expect(screen.queryByText(/Your answers are kept/)).toBeNull();
  expect(screen.queryByRole("button", { name: "Show" })).toBeNull();
  cleanup();

  render(
    <PlanCardView
      card={cameBack({ ...draft, state: "replaced" })}
      state="replaced"
      answer={null}
      onAnswer={onAnswer}
    />,
  );
  await userEvent.click(screen.getByRole("button", { name: "Replaced by a newer card" }));
  expect(screen.getByText("Question 1 of 3")).toBeTruthy();
  // Every idea in full: the pick and the third idea share the scarf's opening.
  expect(screen.getAllByText(SCARF.opens)).toHaveLength(2);
});

test("Change answers brings the kept questions back as steps with the owner's choices", async () => {
  await session([
    LINK,
    said("agent", "", {
      plan_card: cameBack({ chosen: { question_1: 1 }, answered: ["question_1"] }),
    }),
  ]);
  const card = within(screen.getByRole("form", { name: "Ideas card" }));

  await userEvent.click(card.getByRole("button", { name: "Change answers" }));
  expect(card.queryByText(/Your answers are kept/)).toBeNull();
  expect(card.getByText("Question 1 of 3")).toBeTruthy();
  await userEvent.click(card.getByRole("button", { name: "Next" }));
  await userEvent.click(card.getByRole("button", { name: "Next" }));
  expect(card.getByRole("radio", { name: "No" }).getAttribute("aria-checked")).toBe("true");
});

test("a question answered on the card that came back stays a step and joins the next draft", async () => {
  const posted = await session([
    LINK,
    said("agent", "", {
      plan_card: cameBack({ chosen: { question_1: 1 }, answered: ["question_1"] }),
    }),
  ]);
  const card = within(screen.getByRole("form", { name: "Ideas card" }));

  await userEvent.click(card.getByRole("button", { name: "Next" }));
  await userEvent.click(card.getByRole("radio", { name: "30 seconds" }));
  expect(card.getByText("Question 2 of 2")).toBeTruthy();
  await userEvent.click(card.getByRole("button", { name: "Previous question" }));
  const third = card.getByRole("button", { name: "Third", pressed: false });
  await userEvent.click(within(third).getByRole("button", { name: "Show" }));
  await userEvent.click(within(third).getByRole("button", { name: "Change this idea" }));
  await userEvent.type(within(third).getByRole("textbox"), "Shorter");
  await userEvent.click(card.getByRole("button", { name: "Update the ideas" }));

  expect(posted[0].body).toEqual({
    notes: { "2": "Shorter" },
    ideas: [1],
    choices: { question_1: 1, length: 1 },
    answered: ["length", "question_1"],
    own_ticks: true,
  });
});

function giftIdeas(url?: string): PlanCard {
  return {
    ...IDEAS,
    gift_box: url ? { url } : null,
    questions: [
      {
        key: "plan",
        asks: "Which idea?",
        pick: 0,
        choices: [
          idea("Everyday coffee", "Product demo", 15),
          {
            ...idea("A gift for Dad", "Gift", 19),
            shots: [{ shows: "Dad opens the parcel and takes out the mug." }],
            gift_box_ask: true,
          },
        ],
      },
    ],
  };
}

test("adds, changes and removes a gift-box photo without changing the selected idea", async () => {
  const user = userEvent.setup();
  const first = new File(["photo"], "box.png", { type: "image/png" });
  const second = new File(["new photo"], "new-box.jpg", { type: "image/jpeg" });
  const onGiftBox = vi
    .fn<(photo: File | null) => Promise<PlanCard>>()
    .mockResolvedValueOnce(giftIdeas("/box.png"))
    .mockResolvedValueOnce(giftIdeas("/new-box.jpg"))
    .mockResolvedValueOnce(giftIdeas());
  const onAnswer = vi.fn(async () => {});
  render(
    <PlanCardView
      card={giftIdeas()}
      state="open"
      answer={null}
      onAnswer={onAnswer}
      onGiftBox={onGiftBox}
    />,
  );

  const row = screen.getByRole("button", { name: "A gift for Dad" });
  const ask = within(row);
  expect(ask.getByText("This idea shows a gift box")).toBeTruthy();
  expect(
    ask.getByText(
      "Do you send it in your own box? Add a photo and the ad will show it. Without one, I’ll show a plain wrapped gift.",
    ),
  ).toBeTruthy();
  expect(
    within(screen.getByRole("button", { name: "Everyday coffee" })).queryByText(
      "This idea shows a gift box",
    ),
  ).toBeNull();

  await user.click(row);
  expect(row.getAttribute("aria-pressed")).toBe("true");
  row.focus();
  await user.keyboard("{Enter}");
  expect(row.getAttribute("aria-pressed")).toBe("false");
  await user.keyboard(" ");
  expect(row.getAttribute("aria-pressed")).toBe("true");

  const input = row.querySelector<HTMLInputElement>('input[type="file"]');
  if (!input) throw new Error("missing gift photo input");
  const add = ask.getByRole("button", { name: "Add a photo" });
  expect(add.getAttribute("aria-describedby")).toBe(
    ask.getByText(/^Do you send it in your own box/).id,
  );
  add.focus();
  const picker = vi.spyOn(input, "click");
  await user.keyboard("{Enter}");
  expect(picker).toHaveBeenCalled();
  await user.upload(input, first);
  expect(onGiftBox).toHaveBeenNthCalledWith(1, first);
  expect((await ask.findByRole("img", { name: "Your gift box" })).getAttribute("src")).toBe(
    "/box.png",
  );
  expect(ask.getByText("Your gift box is added")).toBeTruthy();
  expect(ask.getByText("This idea will show your box.")).toBeTruthy();
  expect(row.getAttribute("aria-pressed")).toBe("true");

  const change = ask.getByRole("button", { name: "Change" });
  change.focus();
  await user.keyboard(" ");
  expect(picker).toHaveBeenCalledTimes(2);
  await user.upload(input, second);
  expect(onGiftBox).toHaveBeenNthCalledWith(2, second);
  await waitFor(() =>
    expect(ask.getByRole("img", { name: "Your gift box" }).getAttribute("src")).toBe(
      "/new-box.jpg",
    ),
  );
  await user.click(ask.getByRole("button", { name: "Remove" }));
  expect(onGiftBox).toHaveBeenNthCalledWith(3, null);
  expect(await ask.findByRole("button", { name: "Add a photo" })).toBeTruthy();
  expect(row.getAttribute("aria-pressed")).toBe("true");
  expect(onAnswer).not.toHaveBeenCalled();
});

test("reconciles another tab's gift photo updates while a change is in flight", async () => {
  const user = userEvent.setup();
  let finish!: (card: PlanCard) => void;
  const changing = new Promise<PlanCard>((resolve) => {
    finish = resolve;
  });
  const props = {
    state: "open" as const,
    answer: null,
    onAnswer: vi.fn(async () => {}),
    onGiftBox: vi.fn(() => changing),
  };
  const { rerender } = render(<PlanCardView {...props} card={giftIdeas()} />);
  const row = screen.getByRole("button", { name: "A gift for Dad" });
  const ask = within(row);
  expect(ask.getByRole("button", { name: "Add a photo" })).toBeTruthy();

  rerender(<PlanCardView {...props} card={giftIdeas("/other-tab.png")} revision={1} />);
  expect(ask.getByRole("img", { name: "Your gift box" }).getAttribute("src")).toBe(
    "/other-tab.png",
  );
  const input = row.querySelector<HTMLInputElement>('input[type="file"]');
  if (!input) throw new Error("missing gift photo input");
  await user.upload(input, new File(["photo"], "box.png", { type: "image/png" }));
  expect(props.onGiftBox).toHaveBeenCalledOnce();

  rerender(<PlanCardView {...props} card={giftIdeas()} revision={2} />);
  finish(giftIdeas("/stale.png"));
  await waitFor(() =>
    expect(ask.getByRole("button", { name: "Add a photo" }).hasAttribute("disabled")).toBe(false),
  );
  expect(ask.queryByRole("img", { name: "Your gift box" })).toBeNull();
});

test("a gift upload refusal appears in its row and approval stays available", async () => {
  const user = userEvent.setup();
  const onGiftBox = vi.fn(async () => {
    throw new ApiError("This photo is too large.");
  });
  render(
    <PlanCardView
      card={giftIdeas()}
      state="open"
      answer={null}
      onAnswer={async () => {}}
      onGiftBox={onGiftBox}
    />,
  );
  const row = screen.getByRole("button", { name: "A gift for Dad" });
  const input = row.querySelector<HTMLInputElement>('input[type="file"]');
  if (!input) throw new Error("missing gift photo input");
  await user.upload(input, new File(["box"], "box.png", { type: "image/png" }));
  expect((await within(row).findByRole("alert")).textContent).toBe("This photo is too large.");
  expect(within(row).getByRole("button", { name: "Add a photo" })).toBeTruthy();
});

test.each([true, false])(
  "an answered Ideas card shows the gift photo only if saved (%s)",
  async (hasPhoto) => {
    const user = userEvent.setup();
    const answer = { plan: 1 };
    render(
      <PlanCardView
        card={giftIdeas(hasPhoto ? "/box.png" : undefined)}
        state="answered"
        answer={answer}
        onAnswer={async () => {}}
        onGiftBox={vi.fn()}
      />,
    );
    const summary = screen.getByRole("button", { expanded: false });
    await user.click(summary);
    expect(screen.queryByRole("button", { name: /add a photo|change|remove/i })).toBeNull();
    expect(screen.queryByText("This idea shows a gift box")).toBeNull();
    expect(Boolean(screen.queryByRole("img", { name: "Your gift box" }))).toBe(hasPhoto);
  },
);

test("a whole new card that kept answers asks only the rest and shows every idea in full", async () => {
  await session([
    LINK,
    said("agent", "", {
      plan_card: askingCard({
        answers_kept: true,
        chosen: { question_1: 1 },
        answered: ["question_1"],
      }),
    }),
  ]);
  const card = within(screen.getByRole("form", { name: "Ideas card" }));

  expect(card.getByText("Question 1 of 2")).toBeTruthy();
  expect(card.getByText("Your answers are kept: No")).toBeTruthy();
  expect(card.queryByRole("button", { name: "Show" })).toBeNull();
  expect(card.getAllByText(SCARF.opens)).toHaveLength(2);
});

test("on a touch screen Return in each Ideas card box starts a line; the buttons still move on and send", async () => {
  vi.stubGlobal("matchMedia", (query: string) => ({ matches: query === "(pointer: coarse)" }));
  const posted = await session([LINK, said("agent", "", { plan_card: askingCard() })]);
  const card = within(screen.getByRole("form", { name: "Ideas card" }));

  const own = card.getByRole("textbox", { name: "Or describe your own idea" });
  await userEvent.type(own, "A mug{Enter}on a train");
  expect((own as HTMLTextAreaElement).value).toBe("A mug\non a train");
  expect(card.queryByRole("textbox", { name: "Or type your answer" })).toBeNull();
  await userEvent.click(card.getByRole("button", { name: "Next" }));

  const answer = card.getByRole("textbox", { name: "Or type your answer" });
  await userEvent.type(answer, "20 s{Enter}or less");
  expect((answer as HTMLTextAreaElement).value).toBe("20 s\nor less");
  expect(card.getByRole("button", { name: "Next question" })).toBeTruthy();
  await userEvent.click(card.getByRole("button", { name: "Next question" }));
  await userEvent.click(card.getByRole("button", { name: "Make this ad" }));

  await waitFor(() => expect(posted).toHaveLength(1));
  expect(posted[0].body).toEqual({
    choices: { question_1: 0 },
    idea: "A mug\non a train",
    answers: { length: "20 s\nor less" },
  });
});
