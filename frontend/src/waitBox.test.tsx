import { act, cleanup, render, screen, within } from "@testing-library/react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { adsWaitOf, type AdsWait } from "./api";
import { WaitBox, sameAdsWait, waitHeadline } from "./WaitBox";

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
  return {
    for: "ads",
    since: PICKED,
    ads: 3,
    stage: "writing",
    done: null,
    of: null,
    email: null,
    ...more,
  };
}

function stages(): { name: string; state: string | null }[] {
  return within(screen.getByRole("list"))
    .getAllByRole("listitem")
    .map((item) => ({ name: item.textContent ?? "", state: item.getAttribute("data-state") }));
}

test.each([
  [1, "Your ad takes about 10 to 20 minutes"],
  [2, "Your 2 ads take about 20 to 30 minutes"],
  [3, "Your 3 ads take about 20 to 30 minutes"],
  [5, "Your 5 ads take about 30 to 40 minutes"],
])("%i ads are told a range, 1:10 after the pick", (ads, line) => {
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

test.each([
  [1, 20, "Your ad takes about 10 to 20 minutes"],
  [2, 30, "Your 2 ads take about 20 to 30 minutes"],
  [3, 30, "Your 3 ads take about 20 to 30 minutes"],
  [5, 40, "Your 5 ads take about 30 to 40 minutes"],
])("%i ads keep their range until the top, %i minutes, then run late", (ads, high, line) => {
  for (const seconds of [0, (high * 60) / 2, high * 60]) {
    expect(waitHeadline(ads, seconds)).toBe(line);
  }
  expect(waitHeadline(ads, high * 60 + 1)).toBe("Taking longer than usual. Still working.");
});

test("a browser clock behind the server's tells the same range", () => {
  expect(waitHeadline(1, -120)).toBe("Your ad takes about 10 to 20 minutes");
});

test("the head line never counts down or says it is almost ready", () => {
  for (let seconds = 0; seconds <= 40 * 60; seconds += 30) {
    for (const ads of [1, 2, 3, 5]) {
      const line = waitHeadline(ads, seconds);
      expect(line).not.toMatch(/Almost ready|ready in/);
    }
  }
});

test("past the top of the range the box says it is taking longer, stages unchanged", () => {
  render(
    <WaitBox
      otherwise={<p>The agent is working</p>}
      wait={wait({ ads: 1, stage: "filming", done: 2, of: 4 })}
    />,
  );
  act(() => vi.advanceTimersByTime((20 * 60 - 70) * 1000));
  expect(screen.getByText("Your ad takes about 10 to 20 minutes")).toBeTruthy();
  act(() => vi.advanceTimersByTime(1000));
  expect(
    screen.getByText("Taking longer than usual. Still working.", {
      selector: ".wait-box-title",
    }),
  ).toBeTruthy();
  expect(screen.getByText("Filming · 2 of 4")).toBeTruthy();
});

test("only the late line is announced, not the range", () => {
  render(<WaitBox otherwise={<p>The agent is working</p>} wait={wait({ ads: 3 })} />);
  const head = screen.getByText("Your 3 ads take about 20 to 30 minutes");
  expect(head.getAttribute("aria-live")).toBeNull();
  const live = screen.getByRole("group", { name: "Your wait" }).querySelector("[aria-live]");
  expect(live?.getAttribute("aria-live")).toBe("polite");
  expect(live?.textContent).toBe("");
  act(() => vi.advanceTimersByTime((30 * 60 - 70) * 1000));
  expect(live?.textContent).toBe("");
  act(() => vi.advanceTimersByTime(1000));
  expect(live?.textContent).toBe("Taking longer than usual. Still working.");
});

test("with an email coming, the last line names the address", () => {
  render(
    <WaitBox
      otherwise={<p>The agent is working</p>}
      wait={wait({ ads: 1, email: "aryi@shop.example" })}
    />,
  );
  expect(
    screen.getByText(
      "You can close this tab. We'll email you at aryi@shop.example when your ad is ready.",
    ),
  ).toBeTruthy();
  cleanup();
  render(
    <WaitBox
      otherwise={<p>The agent is working</p>}
      wait={wait({ ads: 3, email: "aryi@shop.example" })}
    />,
  );
  expect(
    screen.getByText(
      "You can close this tab. We'll email you at aryi@shop.example when your ads are ready.",
    ),
  ).toBeTruthy();
});

test("a changed email is a changed wait", () => {
  expect(sameAdsWait(wait(), wait())).toBe(true);
  expect(sameAdsWait(wait(), wait({ email: "aryi@shop.example" }))).toBe(false);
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

test("the header's email is taken only when it is a non-empty string", () => {
  const header = (email: unknown) =>
    adsWaitOf(JSON.stringify({ for: "ads", since: PICKED, ads: 2, stage: "writing", email }));
  expect(header("aryi@shop.example")).toEqual(wait({ ads: 2, email: "aryi@shop.example" }));
  expect(header(undefined)).toEqual(wait({ ads: 2 }));
  expect(header("")).toEqual(wait({ ads: 2 }));
  expect(header(" ")).toEqual(wait({ ads: 2 }));
  expect(header(42)).toEqual(wait({ ads: 2 }));
  expect(header({ to: "aryi@shop.example" })).toEqual(wait({ ads: 2 }));
});

test("a round left twice the top of its range gives way to the usual working row", () => {
  render(<WaitBox otherwise={<p>The agent is working</p>} wait={wait({ ads: 1 })} />);
  expect(screen.getByRole("group", { name: "Your wait" })).toBeTruthy();
  act(() => vi.advanceTimersByTime((40 * 60 - 70) * 1000));
  expect(screen.getByRole("group", { name: "Your wait" })).toBeTruthy();
  act(() => vi.advanceTimersByTime(2_000));
  expect(screen.queryByRole("group", { name: "Your wait" })).toBeNull();
  expect(screen.getByText("The agent is working")).toBeTruthy();
});
