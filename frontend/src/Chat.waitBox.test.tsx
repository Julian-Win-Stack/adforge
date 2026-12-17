import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, expect, test, vi } from "vitest";
import { Chat } from "./Chat";
import type { Message } from "./api";

const PICKED = "2026-12-09T10:00:00Z";

afterEach(() => {
  cleanup();
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

function said(role: Message["role"], text: string, created_at = PICKED): Omit<Message, "seq"> {
  return {
    role,
    text,
    level: "",
    created_at,
    attachments: [],
    step: null,
    suggested_note: null,
  };
}

const THREE_ADS = JSON.stringify({
  for: "ads",
  since: PICKED,
  ads: 3,
  stage: "filming",
  done: 4,
  of: 9,
  email: "aryi@shop.example",
});

/** Opens a chat whose poll sends `headers` with its messages, and waits for the first. */
async function open(messages: Omit<Message, "seq">[], headers: Record<string, string>) {
  const numbered = messages.map((message, index) => ({ ...message, seq: index + 1 }));
  vi.stubGlobal("fetch", async (url: string) => {
    const after = Number(new URL(url, "http://x").searchParams.get("after") ?? 0);
    return Response.json(
      numbered.filter((message) => message.seq > after),
      { headers },
    );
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
}

test("while the picked ads are made the wait box takes the working row's place", async () => {
  vi.useFakeTimers({ shouldAdvanceTime: true });
  vi.setSystemTime(new Date(Date.parse(PICKED) + 3 * 60_000 + 10_000));
  // The owner asked something after the pick: the clock still counts from the pick.
  await open(
    [
      said("user", "Make all three"),
      said("user", "Will it show the handle?", "2026-12-09T10:03:00Z"),
    ],
    { "X-Producer-Working": "true", "X-Owner-Wait": THREE_ADS },
  );

  const box = await screen.findByRole("group", { name: "Your wait" });
  expect(box.textContent).toContain("Your 3 ads take about 20 to 30 minutes");
  expect(box.textContent).toContain(
    "You can close this tab. We'll email you at aryi@shop.example when your ads are ready.",
  );
  expect(screen.getByText("Filming · 4 of 9")).toBeTruthy();
  // Counted from the pick (3:10 before the page opened), not from the later question.
  expect(screen.getByRole("timer").textContent).toMatch(/^3:1\d$/);
  expect(screen.queryByRole("group", { name: "The agent's turn" })).toBeNull();
  expect(screen.getByRole("button", { name: "Pause" })).toBeTruthy();
});

test("paused, the chat shows no wait box", async () => {
  await open([said("user", "Make all three")], {
    "X-Producer-Working": "true",
    "X-Session-Paused": "true",
    "X-Owner-Wait": THREE_ADS,
  });
  // The poll that showed the message set the pause too.
  expect(screen.queryByRole("group", { name: "Your wait" })).toBeNull();
  expect(screen.queryByRole("group", { name: "The agent's turn" })).toBeNull();
});

test("waiting on the owner, the chat shows no wait box", async () => {
  await open([said("user", "Make all three")], {
    "X-Producer-Working": "false",
    "X-Waiting-On-Owner": "true",
    "X-Owner-Wait": THREE_ADS,
  });
  await screen.findByText("Waiting for your answer");
  expect(screen.queryByRole("group", { name: "Your wait" })).toBeNull();
});

test("with no wait for ads the working row is today's", async () => {
  await open([said("user", "Make the mug blue")], { "X-Producer-Working": "true" });
  const turn = await screen.findByRole("group", { name: "The agent's turn" });
  expect(turn.textContent).toContain("The agent is working");
  expect(screen.queryByRole("group", { name: "Your wait" })).toBeNull();
});
