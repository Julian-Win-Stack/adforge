import { act, cleanup, render, screen, within } from "@testing-library/react";
import { afterEach, expect, test, vi } from "vitest";
import { Chat } from "./Chat";
import type { IdeasWait, Message } from "./api";

const LATE = "Taking a bit longer than usual. Still working.";

afterEach(() => {
  cleanup();
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

type Poll = {
  ownerWait?: string;
  paused?: boolean;
  waitingOnOwner?: boolean;
  producerWorking?: boolean;
  stepLine?: string;
};

/** What the ideas-wait endpoint answers: a body (200), 204, or a server failure. */
type Answer = IdeasWait | 204 | 500 | "wrong shape";

const STEPS: IdeasWait = {
  page: { state: "done", site: "shop.example", name: "Running Shoes" },
  text: { state: "active", facts: ["4.8 stars"] },
  photos: { state: "active", on_page: 9, picked: null, shown: [] },
  ideas: { state: "waiting" },
  card: null,
};

/** Opens a chat whose owner sent a product link `secondsAgo` seconds ago, polled as `poll`.
 * The ideas-wait endpoint answers from `answers` in turn, the last one again once they run
 * out; `asks` counts its calls. */
async function linkSent(secondsAgo: number, poll: Poll, answers: Answer[] = [204]) {
  const message: Message = {
    seq: 1,
    role: "user",
    text: "Make an ad for my shoes",
    level: "",
    created_at: new Date(Date.now() - secondsAgo * 1000).toISOString(),
    attachments: [],
    step: null,
    suggested_note: null,
  };
  const asks = { count: 0 };
  vi.stubGlobal("fetch", async (url: string) => {
    if (url.includes("/ideas-wait/")) {
      expect(url).toBe("/api/sessions/session-1/ideas-wait/");
      const answer = answers[Math.min(asks.count, answers.length - 1)];
      asks.count += 1;
      if (answer === 204) return new Response(null, { status: 204 });
      if (answer === 500) return new Response("no", { status: 500 });
      if (answer === "wrong shape") return Response.json([]);
      return Response.json(answer);
    }
    const after = Number(new URL(url, "http://x").searchParams.get("after") ?? 0);
    const headers: Record<string, string> = {
      "X-Producer-Working": String(poll.producerWorking ?? true),
      "X-Session-Paused": String(poll.paused ?? false),
      "X-Waiting-On-Owner": String(poll.waitingOnOwner ?? false),
    };
    if (poll.ownerWait !== undefined) headers["X-Owner-Wait"] = poll.ownerWait;
    if (poll.stepLine !== undefined) {
      headers["X-Step-Line"] = JSON.stringify({ place: "", action: poll.stepLine });
    }
    return Response.json(after < 1 ? [message] : [], { headers });
  });
  render(
    <Chat
      sessionId="session-1"
      title="Shoes"
      sidebarOpen
      onShowSidebar={() => {}}
      onSent={() => {}}
    />,
  );
  await screen.findByText("Make an ad for my shoes");
  return asks;
}

const IDEAS_WAIT = JSON.stringify({ for: "ideas" });

/** Lets `ms` of fake time pass, with the asks it starts. */
async function pass(ms: number) {
  await act(() => vi.advanceTimersByTimeAsync(ms));
}

test("while the first ideas are made, the live steps take the working row's place", async () => {
  await linkSent(10, { ownerWait: IDEAS_WAIT, stepLine: "Reading text and picking photos" }, [
    STEPS,
  ]);

  await screen.findByText("Running Shoes");
  const box = screen.getByRole("group", { name: "The agent's turn" });
  expect(within(box).getByText("4.8 stars")).toBeTruthy();
  expect(within(box).getByText("9 photos").tagName).toBe("B");
  expect(within(box).queryByText("Reading text and picking photos")).toBeNull();
  expect(within(box).getByRole("timer").textContent).toBe("0:10");
  expect(document.body.textContent).not.toContain("about 2 minutes");
});

test("the steps are asked for once a second during the ideas wait", async () => {
  vi.useFakeTimers({ shouldAdvanceTime: true });
  const asks = await linkSent(10, { ownerWait: IDEAS_WAIT }, [STEPS]);
  await screen.findByText("Running Shoes");
  const before = asks.count;

  await pass(3000);

  // Real time also passes under these fake timers, so the count has room above 3.
  expect(asks.count - before).toBeGreaterThanOrEqual(3);
  expect(asks.count - before).toBeLessThanOrEqual(6);
});

test("on 204 the asking stops and the working row shows without a time promise", async () => {
  vi.useFakeTimers({ shouldAdvanceTime: true });
  const asks = await linkSent(10, { ownerWait: IDEAS_WAIT, stepLine: "Opening your page" }, [204]);
  await pass(1500);
  const after204 = asks.count;
  expect(after204).toBe(1);

  await pass(4000);

  expect(asks.count).toBe(after204);
  const row = screen.getByRole("group", { name: "The agent's turn" });
  expect(within(row).getByText("Opening your page")).toBeTruthy();
  expect(row.querySelector(".working-head")).toBeNull();
  expect(document.body.textContent).not.toContain("about 2 minutes");
});

test("a failing endpoint leaves the working row, and keeps asking", async () => {
  vi.useFakeTimers({ shouldAdvanceTime: true });
  const asks = await linkSent(10, { ownerWait: IDEAS_WAIT }, [500, 500, STEPS]);
  await pass(1500);

  const row = screen.getByRole("group", { name: "The agent's turn" });
  expect(within(row).getByText("The agent is working")).toBeTruthy();
  expect(row.querySelector(".working-head")).toBeNull();

  await pass(2500);

  expect(asks.count).toBeGreaterThanOrEqual(3);
  expect(await screen.findByText("Running Shoes")).toBeTruthy();
});

test("a failed ask keeps the last answer on screen", async () => {
  vi.useFakeTimers({ shouldAdvanceTime: true });
  await linkSent(10, { ownerWait: IDEAS_WAIT }, [STEPS, 500]);
  await screen.findByText("Running Shoes");

  await pass(3000);

  expect(screen.getByText("Running Shoes")).toBeTruthy();
  expect(screen.queryByText("The agent is working")).toBeNull();
});

test("an answer of another shape is retried like a failure", async () => {
  vi.useFakeTimers({ shouldAdvanceTime: true });
  const asks = await linkSent(10, { ownerWait: IDEAS_WAIT }, ["wrong shape", STEPS]);

  await pass(2500);

  expect(asks.count).toBeGreaterThanOrEqual(2);
  expect(screen.getByText("Running Shoes")).toBeTruthy();
});

test("a 204 once the card is made keeps the steps until the wait ends", async () => {
  vi.useFakeTimers({ shouldAdvanceTime: true });
  const asks = await linkSent(10, { ownerWait: IDEAS_WAIT }, [STEPS, 204]);
  await screen.findByText("Running Shoes");

  await pass(3000);

  expect(asks.count).toBe(2);
  expect(screen.getByText("Running Shoes")).toBeTruthy();
  expect(screen.queryByText("The agent is working")).toBeNull();
});

test("outside the ideas wait the steps are never asked for", async () => {
  vi.useFakeTimers({ shouldAdvanceTime: true });
  const asks = await linkSent(10, {}, [STEPS]);

  await pass(3000);

  expect(asks.count).toBe(0);
  expect(screen.getByText("The agent is working")).toBeTruthy();
});

test("paused, nothing is asked and nothing shows as working", async () => {
  vi.useFakeTimers({ shouldAdvanceTime: true });
  const asks = await linkSent(10, { ownerWait: IDEAS_WAIT, paused: true, producerWorking: false }, [
    STEPS,
  ]);

  await pass(3000);

  expect(asks.count).toBe(0);
  expect(screen.queryByRole("group", { name: "The agent's turn" })).toBeNull();
});

test("waiting on the owner, nothing is asked", async () => {
  vi.useFakeTimers({ shouldAdvanceTime: true });
  const asks = await linkSent(
    10,
    { ownerWait: IDEAS_WAIT, waitingOnOwner: true, producerWorking: false },
    [STEPS],
  );

  expect(await screen.findByText("Waiting for your answer")).toBeTruthy();
  await pass(3000);
  expect(asks.count).toBe(0);
});

test("past 2:30 with no steps, the working row says it is taking a bit longer", async () => {
  await linkSent(151, { ownerWait: IDEAS_WAIT });

  const row = await screen.findByRole("group", { name: "The agent's turn" });
  expect(within(row).getByText(LATE)).toBeTruthy();
  expect(within(row).getByText("The agent is working")).toBeTruthy();
});

test("just before 2:30 the working row has no head line", async () => {
  await linkSent(149, { ownerWait: IDEAS_WAIT });

  const row = screen.getByRole("group", { name: "The agent's turn" });
  expect(row.querySelector(".working-head")).toBeNull();
  expect(screen.queryByText(LATE)).toBeNull();
});

test("past 2:30 with steps, the late line shows under them", async () => {
  await linkSent(151, { ownerWait: IDEAS_WAIT }, [STEPS]);

  await screen.findByText("Running Shoes");
  expect(screen.getByText(LATE)).toBeTruthy();
});

test.each([undefined, "not json", JSON.stringify({ for: "something new" })])(
  "with no wait the row is today's (%s)",
  async (ownerWait) => {
    await linkSent(160, { ownerWait });

    const row = screen.getByRole("group", { name: "The agent's turn" });
    expect(within(row).getByText("The agent is working")).toBeTruthy();
    expect(within(row).queryByText(LATE)).toBeNull();
    expect(row.querySelector(".working-head")).toBeNull();
  },
);

test("once the wait ends the asking stops", async () => {
  vi.useFakeTimers({ shouldAdvanceTime: true });
  const poll: Poll = { ownerWait: IDEAS_WAIT };
  const asks = await linkSent(10, poll, [STEPS]);
  await screen.findByText("Running Shoes");

  delete poll.ownerWait;
  await pass(2500);
  const ended = asks.count;
  await pass(3000);

  expect(asks.count).toBe(ended);
  expect(screen.queryByText("Running Shoes")).toBeNull();
  expect(screen.getByText("The agent is working")).toBeTruthy();
});
