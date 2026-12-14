import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { Chat } from "./Chat";
import type { Message } from "./api";

const NOW = "2026-12-04T10:00:00Z";
const CSRF = "csrf-from-cookie";

beforeEach(() => {
  document.cookie = `csrftoken=${CSRF}; path=/`;
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  document.cookie = "csrftoken=; expires=Thu, 01 Jan 1970 00:00:00 GMT; path=/";
});

function owner(seq: number, text: string, more: Partial<Message> = {}): Message {
  return {
    seq,
    role: "user",
    text,
    level: "",
    created_at: NOW,
    attachments: [],
    step: null,
    suggested_note: null,
    ...more,
  };
}

function openChat() {
  render(
    <Chat
      sessionId="session-1"
      title="Mug"
      sidebarOpen
      onShowSidebar={() => {}}
      onSent={() => {}}
    />,
  );
}

test("Send now shows on a waiting message only, and its mark says it is sending until read", async () => {
  let messages = [owner(1, "The ad is for a mug."), owner(2, "Keep it to ten seconds.")];
  let readUpTo = 1;
  let change = 0;
  const sentNow: string[] = [];
  vi.stubGlobal("fetch", async (raw: string, request?: RequestInit) => {
    const url = new URL(raw, "http://x");
    if (request?.method === "POST" && url.pathname.endsWith("/send-now/")) {
      // Like Django: a signed-in change without the cookie's CSRF token is refused.
      if (new Headers(request.headers).get("X-CSRFToken") !== CSRF) {
        return Response.json({ detail: "CSRF Failed: CSRF token missing." }, { status: 403 });
      }
      sentNow.push(url.pathname);
      const sending = { ...messages[1], sending_now: true, change: ++change };
      messages = [messages[0], sending];
      return Response.json(sending);
    }
    const after = Number(url.searchParams.get("after") ?? 0);
    return Response.json(
      messages.filter(({ seq }) => seq > after),
      {
        headers: {
          "X-Producer-Read-Up-To": String(readUpTo),
          "X-Message-Change": String(change),
          "X-Producer-Working": "true",
        },
      },
    );
  });
  openChat();

  const read = (await screen.findByText("The ad is for a mug.")).closest("li")!;
  expect(within(read).queryByRole("button", { name: "Send waiting message now" })).toBeNull();
  const waiting = screen.getByText("Keep it to ten seconds.").closest("li")!;
  await userEvent.click(within(waiting).getByRole("button", { name: "Send waiting message now" }));

  expect(sentNow).toEqual(["/api/sessions/session-1/messages/2/send-now/"]);
  expect(await within(waiting).findByText("Sending now…")).toBeTruthy();
  for (const name of [
    "Send waiting message now",
    "Edit waiting message",
    "Remove waiting message",
  ]) {
    expect(within(waiting).queryByRole("button", { name })).toBeNull();
  }

  readUpTo = 2;
  await waitFor(() => expect(within(waiting).queryByText("Sending now…")).toBeNull(), {
    timeout: 3000,
  });
});

/** A chat whose agent is `working`, recording what each message sent asked for. */
function chatThatRecordsSends(working: boolean) {
  const sent: Record<string, unknown>[] = [];
  vi.stubGlobal("fetch", async (raw: string, request?: RequestInit) => {
    const url = new URL(raw, "http://x");
    if (request?.method === "POST" && url.pathname.endsWith("/messages/")) {
      const body = JSON.parse(String(request.body)) as Record<string, unknown>;
      sent.push(body);
      const message = owner(10 + sent.length, String(body.text));
      return Response.json({ session: { id: "session-1", paused: false }, message });
    }
    const after = Number(url.searchParams.get("after") ?? 0);
    return Response.json(
      [owner(1, "Make my ad.")].filter(({ seq }) => seq > after),
      {
        headers: {
          "X-Producer-Read-Up-To": "1",
          "X-Producer-Working": String(working),
        },
      },
    );
  });
  openChat();
  return sent;
}

async function typeAndPress(words: string, keys: { metaKey?: boolean; ctrlKey?: boolean }) {
  const box = screen.getByPlaceholderText("Write a message…");
  fireEvent.change(box, { target: { value: words } });
  fireEvent.keyDown(box, { key: "Enter", ...keys });
  await waitFor(() => expect((box as HTMLTextAreaElement).value).toBe(""));
}

test("Cmd or Ctrl+Enter sends with Send now while the agent works; plain Enter queues", async () => {
  const sent = chatThatRecordsSends(true);
  await screen.findByText("Make my ad.");
  await screen.findByRole("group", { name: "The agent's turn" });

  await typeAndPress("Use red.", { ctrlKey: true });
  await typeAndPress("Use blue.", { metaKey: true });
  await typeAndPress("Use green.", {});

  expect(sent.map((body) => [body.text, body.send_now ?? false])).toEqual([
    ["Use red.", true],
    ["Use blue.", true],
    ["Use green.", false],
  ]);
});

test("Ctrl+Enter is a plain send while the agent isn't working", async () => {
  const sent = chatThatRecordsSends(false);
  await screen.findByText("Make my ad.");

  await typeAndPress("Use red.", { ctrlKey: true });

  expect(sent.map((body) => [body.text, body.send_now ?? false])).toEqual([["Use red.", false]]);
});

test("on a touch screen Return in the message box starts a line; the send button sends both lines", async () => {
  vi.stubGlobal("matchMedia", (query: string) => ({ matches: query === "(pointer: coarse)" }));
  const sent = chatThatRecordsSends(false);
  await screen.findByText("Make my ad.");
  const box = screen.getByRole("textbox", { name: "Message" }) as HTMLTextAreaElement;

  await userEvent.type(box, "Use red.{Enter}Keep it short.");
  expect(box.value).toBe("Use red.\nKeep it short.");
  expect(sent).toEqual([]);

  await userEvent.click(screen.getByRole("button", { name: "Send" }));
  await waitFor(() => expect(box.value).toBe(""));
  expect(sent.map((body) => body.text)).toEqual(["Use red.\nKeep it short."]);
});

test("with a keyboard Enter sends and Shift+Enter starts a line", async () => {
  const sent = chatThatRecordsSends(false);
  await screen.findByText("Make my ad.");
  const box = screen.getByRole("textbox", { name: "Message" }) as HTMLTextAreaElement;

  await userEvent.type(box, "Use red.{Shift>}{Enter}{/Shift}Keep it short.");
  expect(box.value).toBe("Use red.\nKeep it short.");
  expect(sent).toEqual([]);

  await userEvent.type(box, "{Enter}");
  await waitFor(() => expect(box.value).toBe(""));
  expect(sent.map((body) => body.text)).toEqual(["Use red.\nKeep it short."]);
});
