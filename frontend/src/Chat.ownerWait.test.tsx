import { cleanup, render, screen, within } from "@testing-library/react";
import { afterEach, expect, test, vi } from "vitest";
import { Chat } from "./Chat";
import type { Message } from "./api";

const IDEAS = "Your three ideas arrive in about 2 minutes";
const LATE = "Taking a bit longer than usual. Still working.";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

type Poll = {
  ownerWait?: string;
  paused?: boolean;
  waitingOnOwner?: boolean;
  producerWorking?: boolean;
  stepLine?: string;
};

/** Opens a chat whose owner sent a product link `secondsAgo` seconds ago, polled as `poll`. */
async function linkSent(secondsAgo: number, poll: Poll) {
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
  vi.stubGlobal("fetch", async (url: string) => {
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
}

const IDEAS_WAIT = JSON.stringify({ for: "ideas" });

test("while the first ideas are on their way, the row says when they arrive above the Step line", async () => {
  await linkSent(10, { ownerWait: IDEAS_WAIT, stepLine: "Reading text and picking photos" });

  const row = screen.getByRole("group", { name: "The agent's turn" });
  const head = within(row).getByText(IDEAS);
  const step = within(row).getByText("Reading text and picking photos");
  expect(head.compareDocumentPosition(step) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  expect(head.closest("[aria-live='polite']")).toBeTruthy();
  expect(within(row).getByRole("timer").textContent).toBe("0:10");
});

test("past 2:30 the head line says it is taking a bit longer", async () => {
  await linkSent(151, { ownerWait: IDEAS_WAIT });

  const row = screen.getByRole("group", { name: "The agent's turn" });
  expect(within(row).getByText(LATE)).toBeTruthy();
  expect(within(row).queryByText(IDEAS)).toBeNull();
  expect(within(row).getByText("The agent is working")).toBeTruthy();
});

test("just before 2:30 the head line still tells the time", async () => {
  await linkSent(149, { ownerWait: IDEAS_WAIT });

  expect(screen.getByText(IDEAS)).toBeTruthy();
});

test("paused, there is no head line", async () => {
  await linkSent(10, { ownerWait: IDEAS_WAIT, paused: true, producerWorking: false });

  expect(screen.queryByText(IDEAS)).toBeNull();
  expect(screen.queryByRole("group", { name: "The agent's turn" })).toBeNull();
});

test("waiting on the owner, there is no head line", async () => {
  await linkSent(10, { ownerWait: IDEAS_WAIT, waitingOnOwner: true, producerWorking: false });

  expect(await screen.findByText("Waiting for your answer")).toBeTruthy();
  expect(screen.queryByText(IDEAS)).toBeNull();
});

test.each([undefined, "not json", JSON.stringify({ for: "something new" })])(
  "with no wait the row is today's (%s)",
  async (ownerWait) => {
    await linkSent(10, { ownerWait });

    const row = screen.getByRole("group", { name: "The agent's turn" });
    expect(within(row).getByText("The agent is working")).toBeTruthy();
    expect(within(row).queryByText(IDEAS)).toBeNull();
    expect(within(row).queryByText(LATE)).toBeNull();
    expect(row.querySelector(".working-head")).toBeNull();
  },
);
