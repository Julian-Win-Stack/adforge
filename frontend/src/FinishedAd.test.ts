import { expect, test } from "vitest";
import { adLength, ideaTitles } from "./FinishedAd";
import type { Message, PlanCard } from "./api";

function message(seq: number, more: Partial<Message>): Message {
  return {
    seq,
    role: "agent",
    level: "",
    text: "",
    created_at: "2026-12-02T10:00:00Z",
    attachments: [],
    step: null,
    suggested_note: null,
    ...more,
  };
}

const idea = (title: string) => ({
  kind: "story",
  why: "",
  seconds: 15,
  title,
  built_on: "",
  opens: "",
});

function card(answer: PlanCard["answer"] = null): PlanCard {
  return {
    id: 7,
    opening: "",
    buy: "",
    questions: [
      {
        key: "plan",
        asks: "Which idea?",
        choices: [idea("The Empty Tomb"), idea("Solid Silver"), idea("A Gift")],
        pick: 0,
      },
    ],
    state: answer ? "answered" : "open",
    answer,
  };
}

test("each ad gets the title of the idea it was made from", () => {
  const titles = ideaTitles([
    message(1, { plan_card: card() }),
    message(2, {
      role: "user",
      answers_plan_card: 7,
      plan_card_answer: { plan: [0, 2], ads: [1, 3] } as PlanCard["answer"],
    }),
  ]);
  expect([...titles]).toEqual([
    [1, "The Empty Tomb"],
    [3, "A Gift"],
  ]);
});

test("ads the agent started from the card later, or from a changed idea, take the card's titles", () => {
  const titles = ideaTitles([
    message(1, { plan_card: card() }),
    message(2, {
      role: "user",
      answers_plan_card: 7,
      plan_card_answer: {
        plan: null,
        idea: "do all 3, but change #2",
        ad_titles: { "1": "The Empty Tomb", "2": "A Changed Walk", "3": "A Gift" },
      } as unknown as PlanCard["answer"],
    }),
  ]);
  expect([...titles]).toEqual([
    [1, "The Empty Tomb"],
    [2, "A Changed Walk"],
    [3, "A Gift"],
  ]);
});

test("one idea names the chat's one ad; the owner's own idea and an open card name none", () => {
  expect([...ideaTitles([message(1, { plan_card: card({ plan: 1 }) })])]).toEqual([
    [0, "Solid Silver"],
  ]);
  expect([...ideaTitles([message(1, { plan_card: card({ plan: null, idea: "Mine" }) })])]).toEqual(
    [],
  );
  expect([...ideaTitles([message(1, { plan_card: card() })])]).toEqual([]);
});

test("an ad's length is where its last scene ends, unknown without scene times", () => {
  expect(
    adLength([
      { scene: 1, start: 0, end: 4.5 },
      { scene: 2, start: 4.5, end: 15.25 },
    ]),
  ).toBe(15.25);
  expect(adLength(null)).toBeNull();
  expect(adLength([])).toBeNull();
});
