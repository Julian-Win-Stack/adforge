import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, expect, test, vi } from "vitest";
import { Chat } from "./Chat";
import type { FreeAdsLimit, Message } from "./api";

// The free ad limit stopping an ad asked for in words (spec #1535, ticket #1537): the stop box
// shows under the notice while no ad can start in the chat.

const NOW = "2026-12-10T10:00:00Z";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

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

const USED: FreeAdsLimit = {
  left: 0,
  free_left: 0,
  first_product: true,
  asked: false,
  paused: false,
};

async function chatWith(limit: FreeAdsLimit | null, asked = 1) {
  const messages = [
    said("user", "Make another ad.", { seq: 1 }),
    said("notice", "I can't start another ad in this chat.", {
      seq: 2,
      level: "info",
      wants_more_ads: true,
    }),
    ...Array.from({ length: asked - 1 }, (_, i) =>
      said("notice", "I can't start another ad in this chat.", {
        seq: 3 + i,
        level: "info",
        wants_more_ads: true,
      }),
    ),
  ];
  vi.stubGlobal("fetch", async (url: string) => {
    const after = Number(new URL(url, "http://x").searchParams.get("after") ?? 0);
    return Response.json(
      messages.filter((message) => message.seq > after),
      { headers: limit ? { "X-Ad-Limit": JSON.stringify(limit) } : {} },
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
  await screen.findAllByText("I can't start another ad in this chat.");
}

test("the stop box shows under the notice when no ad is left", async () => {
  await chatWith(USED);

  expect(await screen.findByText("You've used your 3 free ads. Want to make more?")).toBeTruthy();
});

test("the stop box says why in a chat for another product", async () => {
  await chatWith({ ...USED, first_product: false });

  expect(
    await screen.findByText(
      "Your 3 free ads were for your first product. Want to make ads for this one too?",
    ),
  ).toBeTruthy();
});

test("once ads are added the notice stays but the stop box goes", async () => {
  await chatWith({ ...USED, left: 3 });

  await screen.findByText("I can't start another ad in this chat.");
  expect(screen.queryByText(/Want to make more/)).toBeNull();
  expect(screen.queryByText(/ads? left/)).toBeNull();
});

test("asked again, only the latest notice shows the stop box", async () => {
  await chatWith(USED, 3);

  await screen.findByText("You've used your 3 free ads. Want to make more?");
  expect(screen.getAllByText("I can't start another ad in this chat.")).toHaveLength(3);
  expect(screen.getAllByText("You've used your 3 free ads. Want to make more?")).toHaveLength(1);
});
