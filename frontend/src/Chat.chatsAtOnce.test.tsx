import { cleanup, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, test, vi } from "vitest";
import { Chat } from "./Chat";
import type { Message } from "./api";

// Chats at once (ticket #1561): a message refused because two of the shop's other chats are
// working shows the server's sentence, as a busy refusal does, and keeps what was typed.

const REFUSED =
  "Two of your chats are making ads right now. This one can start when one of them finishes.";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

const FIRST: Message = {
  seq: 1,
  role: "user",
  text: "Make an ad for https://shop.example/mug",
  level: "",
  created_at: "2026-12-10T10:00:00Z",
  attachments: [],
  step: null,
  suggested_note: null,
};

test("a message refused for too many chats at once shows the sentence and keeps the words", async () => {
  const sent: string[] = [];
  vi.stubGlobal("fetch", async (url: string, init?: RequestInit) => {
    if (init?.method === "POST") {
      sent.push(url);
      return Response.json({ detail: REFUSED, code: "chats_at_once" }, { status: 409 });
    }
    const after = Number(new URL(url, "http://x").searchParams.get("after") ?? 0);
    return Response.json([FIRST].filter((message) => message.seq > after));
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
  const box = screen.getByRole("textbox");

  await userEvent.type(box, "Make the music louder.{Enter}");

  await waitFor(() => expect(sent).toHaveLength(1));
  expect((await screen.findByRole("alert")).textContent).toBe(REFUSED);
  expect(box).toHaveProperty("value", "Make the music louder.");
});
