import { act, cleanup, render, screen, within } from "@testing-library/react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { PlanCardWriting, type WritingCard } from "./PlanCardWriting";

beforeEach(() => {
  vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout", "setInterval", "clearInterval"] });
});

afterEach(() => {
  cleanup();
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

const OPENING = "Three ways to sell the Parker studs.";

function view() {
  return screen.getByRole("group", { name: "Ideas card being written" });
}

/** Lets every word the view holds back come in. */
function settle() {
  act(() => {
    vi.advanceTimersByTime(3000);
  });
}

/** The view has nothing to click, tick or type in. */
function expectNoControls() {
  const card = view();
  expect(within(card).queryAllByRole("checkbox")).toEqual([]);
  expect(within(card).queryAllByRole("radio")).toEqual([]);
  expect(within(card).queryAllByRole("button")).toEqual([]);
  expect(within(card).queryAllByRole("textbox")).toEqual([]);
  expect(card.querySelectorAll("button, input, textarea, select, a")).toHaveLength(0);
  expect(within(card).queryByText("Agent's pick")).toBeNull();
  expect(within(card).queryByText("Next")).toBeNull();
}

function head() {
  return within(view()).getByTestId("writing-count").textContent;
}

function ghosts() {
  return view().querySelectorAll(".plan-card-ghost");
}

function bars() {
  return [...view().querySelectorAll(".plan-card-writing-bar")].map(
    (bar) => (bar as HTMLElement).dataset.state,
  );
}

function dots() {
  return view().querySelectorAll(".plan-card-writing-dot");
}

test("with only the opening, the head says the ideas are being written and three grey rows wait", () => {
  render(
    <PlanCardWriting card={{ opening: OPENING, ideas: [], ideas_done: false }} since={null} />,
  );
  settle();

  expect(head()).toBe("Writing the ideas");
  expect(view().textContent).toContain(OPENING);
  expect(within(view()).getByText("Which ideas should I make?")).toBeTruthy();
  expect(ghosts()).toHaveLength(3);
  expect(bars()).toEqual(["waiting", "waiting", "waiting"]);
  // The dot sits at the end of the opening.
  expect(dots()).toHaveLength(0);
  expect(view().querySelector('.plan-card-writing-opening[data-writing="true"]')).not.toBeNull();
  expectNoControls();
});

test("the opening is drawn as the finished card draws it, with an unclosed bold left out", () => {
  const { rerender } = render(
    <PlanCardWriting
      card={{ opening: "Three ways.\n\nThe **gold st", ideas: [], ideas_done: false }}
      since={null}
    />,
  );
  settle();
  const prose = () => view().querySelector(".prose") as HTMLElement;
  expect(prose().querySelectorAll("p")).toHaveLength(2);
  expect(prose().textContent).toBe("Three ways.The gold st");
  expect(prose().querySelector("strong")).toBeNull();

  rerender(
    <PlanCardWriting
      card={{ opening: "Three ways.\n\nThe **gold studs** shine.", ideas: [], ideas_done: false }}
      since={null}
    />,
  );
  settle();
  expect(prose().querySelector("strong")?.textContent).toBe("gold studs");
  expect(prose().textContent).toBe("Three ways.The gold studs shine.");
});

test("a card with a fourth idea draws it, and a card closed at two drops the grey row", () => {
  const one = (title: string) => ({ title, opens: `The ${title} ad.` });
  const { rerender } = render(
    <PlanCardWriting
      card={{ opening: "", ideas: [one("A"), one("B"), one("C"), one("D")], ideas_done: false }}
      since={null}
    />,
  );
  settle();
  expect(head()).toBe("Writing idea 4 of 4");
  expect(view().querySelectorAll(".plan-card-row")).toHaveLength(4);
  expect(bars()).toEqual(["done", "done", "done", "now"]);
  expect(dots()).toHaveLength(1);

  rerender(
    <PlanCardWriting
      card={{ opening: "", ideas: [one("A"), one("B")], ideas_done: true }}
      since={null}
    />,
  );
  expect(head()).toBe("Choosing my pick");
  expect(view().querySelectorAll(".plan-card-row")).toHaveLength(2);
  expect(ghosts()).toHaveLength(0);
});

test("idea 1 being written mid-word shows its words and an Ember dot, ideas 2 and 3 as grey rows", () => {
  const card: WritingCard = {
    opening: OPENING,
    ideas: [
      {
        title: "Gift she keeps",
        opens: "A daughter hands her mom a small box",
        shots: [{ shows: "Close on the box opening" }, { shows: "Mom's face as sh" }],
      },
    ],
    ideas_done: false,
  };
  render(<PlanCardWriting card={card} since={null} />);
  settle();

  expect(head()).toBe("Writing idea 1 of 3");
  expect(bars()).toEqual(["now", "waiting", "waiting"]);
  const row = view().querySelector(".plan-card-row") as HTMLElement;
  expect(row.querySelector(".plan-card-title")?.textContent).toBe("Gift she keeps");
  expect(row.textContent).toContain("A daughter hands her mom a small box");
  const shots = within(row).getByRole("list", { name: "Shots" });
  expect(
    within(shots)
      .getAllByRole("listitem")
      .map((item) => item.textContent),
  ).toEqual(["1.Close on the box opening", "2.Mom's face as sh"]);
  // The text ends where the answer ends, mid-word, with the dot after it.
  const dot = dots();
  expect(dot).toHaveLength(1);
  expect(row.contains(dot[0])).toBe(true);
  expect(ghosts()).toHaveLength(2);
  expectNoControls();
});

test("idea 1 finished and idea 2 started with no words: the dot waits at idea 2's start", () => {
  const card: WritingCard = {
    opening: OPENING,
    ideas: [
      {
        title: "Gift she keeps",
        opens: "A daughter hands her mom a small box.",
        sells: "A gift that lasts",
        facts: ["Mom and daughter", "No talking", "5 shots"],
        shots: [{ shows: "Close on the box opening" }],
      },
      {},
    ],
    ideas_done: false,
  };
  render(<PlanCardWriting card={card} since={null} />);
  settle();

  expect(head()).toBe("Writing idea 2 of 3");
  expect(bars()).toEqual(["done", "now", "waiting"]);
  const rows = view().querySelectorAll(".plan-card-row");
  expect(rows).toHaveLength(2);
  expect(rows[0].textContent).toContain("Mom and daughter · No talking · 5 shots");
  expect(rows[0].textContent).toContain("Sells: A gift that lasts");
  const dot = dots();
  expect(dot).toHaveLength(1);
  expect(rows[1].contains(dot[0])).toBe(true);
  expect(rows[1].textContent).toBe("");
  expect(ghosts()).toHaveLength(1);
  expectNoControls();
});

test("with all three written and the ideas closed, the head says it is choosing its pick", () => {
  const one = (title: string) => ({
    title,
    opens: `The whole ${title} ad.`,
    sells: "A gift",
    facts: ["No talking"],
    shots: [{ shows: `${title} shot` }],
  });
  const card: WritingCard = {
    opening: OPENING,
    ideas: [one("First"), one("Second"), one("Third")],
    ideas_done: true,
  };
  render(<PlanCardWriting card={card} since={null} />);
  settle();

  expect(head()).toBe("Choosing my pick");
  expect(bars()).toEqual(["done", "done", "done"]);
  expect(ghosts()).toHaveLength(0);
  expect(dots()).toHaveLength(0);
  expect(view().querySelectorAll(".plan-card-row")).toHaveLength(3);
  expectNoControls();
});

test("the clock counts from the start of the agent's turn", () => {
  vi.useFakeTimers({ toFake: ["setInterval", "clearInterval", "Date"] });
  vi.setSystemTime(new Date("2026-12-10T10:01:40Z"));
  render(
    <PlanCardWriting
      card={{ opening: "", ideas: [], ideas_done: false }}
      since="2026-12-10T10:00:00Z"
    />,
  );
  expect(within(view()).getByRole("timer").textContent).toBe("1:40");
});

test("words flow in over about a second, and the next answer's words follow without the first's coming in again", () => {
  const first: WritingCard = {
    opening: "",
    ideas: [{ title: "Gift she keeps", opens: "A daughter hands her mom" }],
    ideas_done: false,
  };
  const { rerender } = render(<PlanCardWriting card={first} since={null} />);
  const row = () => view().querySelector(".plan-card-row") as HTMLElement;
  const words = () => [...row().querySelectorAll(".plan-card-word")];

  // Not every word at once: they come one after another.
  act(() => {
    vi.advanceTimersByTime(200);
  });
  const early = words().length;
  expect(early).toBeGreaterThan(0);
  expect(early).toBeLessThan(8);
  act(() => {
    vi.advanceTimersByTime(1000);
  });
  expect(words().map((word) => word.textContent)).toEqual([
    "Gift ",
    "she ",
    "keeps",
    "A ",
    "daughter ",
    "hands ",
    "her ",
    "mom",
  ]);
  const shownBefore = words();

  rerender(
    <PlanCardWriting
      card={{
        ...first,
        ideas: [{ title: "Gift she keeps", opens: "A daughter hands her mom a small box" }],
      }}
      since={null}
    />,
  );
  // The words already on screen are the same elements: nothing mounts (and fades) again.
  expect(words().slice(0, 8)).toEqual(shownBefore);
  expect(row().textContent).not.toContain("small");
  act(() => {
    vi.advanceTimersByTime(1000);
  });
  expect(words().slice(0, 8)).toEqual(shownBefore);
  expect(row().textContent).toContain("A daughter hands her mom a small box");
});

test("a word cut mid-way grows in place when the rest of it arrives", () => {
  const { rerender } = render(
    <PlanCardWriting
      card={{ opening: "", ideas: [{ title: "Gift she ke" }], ideas_done: false }}
      since={null}
    />,
  );
  settle();
  const cut = view().querySelectorAll(".plan-card-word")[2];
  expect(cut.textContent).toBe("ke");
  rerender(
    <PlanCardWriting
      card={{ opening: "", ideas: [{ title: "Gift she keeps" }], ideas_done: false }}
      since={null}
    />,
  );
  expect(view().querySelectorAll(".plan-card-word")[2]).toBe(cut);
  expect(cut.textContent).toBe("keeps");
});

test("a text the agent rewrote is shown as it now is, at once", () => {
  const { rerender } = render(
    <PlanCardWriting
      card={{
        opening: "",
        ideas: [{ title: "Gift she keeps", opens: "A daughter hands her mom a box" }],
        ideas_done: false,
      }}
      since={null}
    />,
  );
  settle();
  rerender(
    <PlanCardWriting
      card={{
        opening: "",
        ideas: [{ title: "Morning ritual", opens: "She pours her coffee" }],
        ideas_done: false,
      }}
      since={null}
    />,
  );
  const row = view().querySelector(".plan-card-row") as HTMLElement;
  expect(row.textContent).toContain("Morning ritual");
  expect(row.textContent).toContain("She pours her coffee");
  expect(row.textContent).not.toContain("daughter");
});

test("never shows text the answer does not hold", () => {
  const { rerender } = render(
    <PlanCardWriting
      card={{ opening: "", ideas: [{ title: "Gift she keeps" }], ideas_done: false }}
      since={null}
    />,
  );
  settle();
  rerender(<PlanCardWriting card={{ opening: "", ideas: [], ideas_done: false }} since={null} />);
  expect(view().textContent).not.toContain("Gift");
  expect(ghosts()).toHaveLength(3);
});

test("with reduced motion, words appear as they arrive", () => {
  vi.stubGlobal("matchMedia", (query: string) => ({
    matches: query === "(prefers-reduced-motion: reduce)",
  }));
  render(
    <PlanCardWriting
      card={{
        opening: "",
        ideas: [{ title: "Gift she keeps", opens: "A daughter hands her mom a small box" }],
        ideas_done: false,
      }}
      since={null}
    />,
  );
  expect(view().textContent).toContain("A daughter hands her mom a small box");
});
