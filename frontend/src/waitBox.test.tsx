import { act, cleanup, render, screen, within } from "@testing-library/react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { adsWaitOf, type AdsWait } from "./api";
import { WaitBox, waitHeadline } from "./WaitBox";

const PICKED = "2026-12-09T10:00:00Z";

beforeEach(() => {
  vi.useFakeTimers();
  vi.setSystemTime(new Date(Date.parse(PICKED) + 70_000));
});

afterEach(() => {
  cleanup();
  vi.useRealTimers();
});

function wait(more: Partial<AdsWait> = {}): AdsWait {
  return { for: "ads", since: PICKED, ads: 3, stage: "writing", done: null, of: null, ...more };
}

function stages(): { name: string; state: string | null }[] {
  return within(screen.getByRole("list"))
    .getAllByRole("listitem")
    .map((item) => ({ name: item.textContent ?? "", state: item.getAttribute("data-state") }));
}

test.each([
  [1, "Your ad will be ready in about 7 minutes"],
  [2, "Your 2 ads will be ready in about 11 minutes"],
  [3, "Your 3 ads will be ready in about 14 minutes"],
  [5, "Your 5 ads will be ready in about 19 minutes"],
])("%i ads are told the minutes left, 1:10 after the pick", (ads, line) => {
  render(<WaitBox otherwise={<p>The agent is working</p>} wait={wait({ ads })} />);
  expect(screen.getByText(line)).toBeTruthy();
});

test("one ad is told in the singular, several in the plural", () => {
  render(<WaitBox otherwise={<p>The agent is working</p>} wait={wait({ ads: 1 })} />);
  expect(
    screen.getByText(
      "Your ad is several filmed shots, and each shot is checked before it goes in.",
    ),
  ).toBeTruthy();
  expect(
    screen.getByText(
      "You can close this tab. Your ad keeps being made and will be here when you come back.",
    ),
  ).toBeTruthy();
  cleanup();
  render(<WaitBox otherwise={<p>The agent is working</p>} wait={wait({ ads: 3 })} />);
  expect(
    screen.getByText(
      "Each ad is several filmed shots, and each shot is checked before it goes in.",
    ),
  ).toBeTruthy();
  expect(
    screen.getByText(
      "You can close this tab. Your ads keep being made and will be here when you come back.",
    ),
  ).toBeTruthy();
});

test("the clock counts up from the pick", () => {
  render(<WaitBox otherwise={<p>The agent is working</p>} wait={wait()} />);
  expect(screen.getByRole("timer").textContent).toBe("1:10");
  act(() => vi.advanceTimersByTime(5_000));
  expect(screen.getByRole("timer").textContent).toBe("1:15");
});

test("each stage marks the ones before it done and shows its own count", () => {
  render(<WaitBox otherwise={<p>The agent is working</p>} wait={wait()} />);
  expect(stages()).toEqual([
    { name: "Writing the scenes", state: "current" },
    { name: "Pictures", state: "later" },
    { name: "Filming", state: "later" },
    { name: "Joining", state: "later" },
  ]);
  cleanup();
  render(
    <WaitBox
      otherwise={<p>The agent is working</p>}
      wait={wait({ stage: "pictures", done: 5, of: 12 })}
    />,
  );
  expect(stages()).toEqual([
    { name: "Writing the scenes", state: "done" },
    { name: "Pictures · 5 of 12", state: "current" },
    { name: "Filming", state: "later" },
    { name: "Joining", state: "later" },
  ]);
  cleanup();
  render(
    <WaitBox
      otherwise={<p>The agent is working</p>}
      wait={wait({ stage: "filming", done: 10, of: 12 })}
    />,
  );
  expect(stages().map(({ state }) => state)).toEqual(["done", "done", "current", "later"]);
  expect(screen.getByText("Filming · 10 of 12")).toBeTruthy();
  cleanup();
  render(
    <WaitBox
      otherwise={<p>The agent is working</p>}
      wait={wait({ stage: "joining", done: 1, of: 3 })}
    />,
  );
  expect(stages().map(({ state }) => state)).toEqual(["done", "done", "done", "current"]);
  expect(screen.getByText("Joining · 1 of 3 done")).toBeTruthy();
  cleanup();
  render(
    <WaitBox
      otherwise={<p>The agent is working</p>}
      wait={wait({ ads: 1, stage: "joining", done: 0, of: 1 })}
    />,
  );
  expect(screen.getByText("Joining")).toBeTruthy();
});

test("the head line counts the minutes left down, rounded up", () => {
  expect(waitHeadline(1, 0)).toBe("Your ad will be ready in about 8 minutes");
  expect(waitHeadline(1, 59)).toBe("Your ad will be ready in about 8 minutes");
  expect(waitHeadline(1, 60)).toBe("Your ad will be ready in about 7 minutes");
  expect(waitHeadline(3, 4 * 60 + 30)).toBe("Your 3 ads will be ready in about 11 minutes");
  expect(waitHeadline(1, 6 * 60 + 1)).toBe("Your ad will be ready in about 2 minutes");
  expect(waitHeadline(1, 7 * 60)).toBe("Your ad will be ready in about 1 minute");
  expect(waitHeadline(2, 11 * 60 + 59)).toBe("Your 2 ads will be ready in about 1 minute");
});

test("a browser clock behind the server's never tells more than the told minutes", () => {
  expect(waitHeadline(1, -120)).toBe("Your ad will be ready in about 8 minutes");
  expect(waitHeadline(3, -1)).toBe("Your 3 ads will be ready in about 15 minutes");
});

test("the box's head line goes down as the clock goes up", () => {
  render(<WaitBox otherwise={<p>The agent is working</p>} wait={wait({ ads: 1 })} />);
  expect(screen.getByText("Your ad will be ready in about 7 minutes")).toBeTruthy();
  act(() => vi.advanceTimersByTime(3 * 60 * 1000));
  expect(screen.getByText("Your ad will be ready in about 4 minutes")).toBeTruthy();
});

test("at the told time the head line says it is almost ready", () => {
  expect(waitHeadline(1, 8 * 60)).toBe("Almost ready");
  expect(waitHeadline(3, 16 * 60)).toBe("Almost ready");
});

test("past the told time by a quarter the head line says it is taking longer", () => {
  expect(waitHeadline(3, 18 * 60 + 45)).toBe("Almost ready");
  expect(waitHeadline(3, 18 * 60 + 46)).toBe("Taking a bit longer than usual. Still working.");
  expect(waitHeadline(1, 10 * 60 + 1)).toBe("Taking a bit longer than usual. Still working.");
  expect(waitHeadline(2, 15 * 60 + 1)).toBe("Taking a bit longer than usual. Still working.");
  expect(waitHeadline(4, 25 * 60)).toBe("Almost ready");
  expect(waitHeadline(4, 25 * 60 + 1)).toBe("Taking a bit longer than usual. Still working.");

  render(
    <WaitBox
      otherwise={<p>The agent is working</p>}
      wait={wait({ ads: 1, stage: "filming", done: 2, of: 4 })}
    />,
  );
  act(() => vi.advanceTimersByTime((10 * 60 - 70 + 1) * 1000));
  expect(
    screen.getByText("Taking a bit longer than usual. Still working.", {
      selector: ".wait-box-title",
    }),
  ).toBeTruthy();
  expect(screen.getByText("Filming · 2 of 4")).toBeTruthy();
});

test("only Almost ready and the late line are announced, not each minute", () => {
  render(<WaitBox otherwise={<p>The agent is working</p>} wait={wait({ ads: 1 })} />);
  const head = screen.getByText("Your ad will be ready in about 7 minutes");
  expect(head.getAttribute("aria-live")).toBeNull();
  const live = screen.getByRole("group", { name: "Your wait" }).querySelector("[aria-live]");
  expect(live?.getAttribute("aria-live")).toBe("polite");
  expect(live?.textContent).toBe("");
  act(() => vi.advanceTimersByTime((8 * 60 - 70) * 1000));
  expect(live?.textContent).toBe("Almost ready");
  act(() => vi.advanceTimersByTime(2 * 60 * 1000 + 1000));
  expect(live?.textContent).toBe("Taking a bit longer than usual. Still working.");
});

test("the header is read only when it is a wait for ads", () => {
  expect(adsWaitOf(null)).toBeNull();
  expect(adsWaitOf("not json")).toBeNull();
  expect(adsWaitOf(JSON.stringify({ for: "ideas" }))).toBeNull();
  expect(adsWaitOf(JSON.stringify({ for: "ads", since: PICKED, ads: 2, stage: "nap" }))).toBeNull();
  expect(
    adsWaitOf(JSON.stringify({ for: "ads", since: PICKED, ads: 2, stage: "writing" })),
  ).toEqual(wait({ ads: 2 }));
  expect(
    adsWaitOf(
      JSON.stringify({ for: "ads", since: PICKED, ads: 2, stage: "filming", done: 3, of: 8 }),
    ),
  ).toEqual(wait({ ads: 2, stage: "filming", done: 3, of: 8 }));
});

test("a round left three times past its told time gives way to the usual working row", () => {
  render(<WaitBox otherwise={<p>The agent is working</p>} wait={wait({ ads: 1 })} />);
  expect(screen.getByRole("group", { name: "Your wait" })).toBeTruthy();
  act(() => vi.advanceTimersByTime((24 * 60 - 70) * 1000));
  expect(screen.getByRole("group", { name: "Your wait" })).toBeTruthy();
  act(() => vi.advanceTimersByTime(2_000));
  expect(screen.queryByRole("group", { name: "Your wait" })).toBeNull();
  expect(screen.getByText("The agent is working")).toBeTruthy();
});
