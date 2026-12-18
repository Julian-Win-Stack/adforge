import { act, cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, expect, test, vi } from "vitest";
import { Chat } from "./Chat";
import type { Message } from "./api";

// The pointer at Mark a fix on a shop owner's first batch of ads (ticket #1807).

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

const WORDS =
  "Something wrong? Pause the video where it's wrong, press Mark a fix, and tell the agent what to change. Fixes are free.";

function finished(seq: number, ad: number): Message {
  return {
    seq,
    role: "agent",
    level: "",
    text: `Ad ${ad} is ready.`,
    created_at: "2026-12-17T10:00:00Z",
    attachments: [{ ad, kind: "video", position: 1, scene: null, url: `/media/ad${ad}.mp4` }],
    step: null,
    suggested_note: null,
    ad,
  };
}

/** A chat with these ads finished, the server pointing at `pointed`. Returns what was posted
 * to the pointer's address and every address called. */
async function renderChat({
  ads = [1],
  pointed = [1],
  staff = false,
  someoneElses = staff,
}: {
  ads?: number[];
  pointed?: number[];
  staff?: boolean;
  someoneElses?: boolean;
} = {}) {
  const conversation = ads.map((ad, index) => finished(index + 1, ad));
  const posted: unknown[] = [];
  const called: string[] = [];
  vi.spyOn(HTMLMediaElement.prototype, "play").mockResolvedValue(undefined);
  vi.spyOn(HTMLMediaElement.prototype, "pause").mockImplementation(() => {});
  vi.stubGlobal("fetch", async (url: string, request?: RequestInit) => {
    const path = new URL(url, "http://test");
    called.push(path.pathname);
    if (path.pathname.endsWith("/fix-pointer/")) {
      if (request?.method === "POST") {
        posted.push(JSON.parse(String(request.body)));
        return new Response(null, { status: 204 });
      }
      return Response.json({ ads: pointed });
    }
    if (path.pathname.endsWith("/post-question/")) return Response.json({ ads: [] });
    if (path.pathname.endsWith("/scenes/")) return Response.json([]);
    const after = Number(path.searchParams.get("after") ?? 0);
    return Response.json(conversation.filter((one) => one.seq > after));
  });
  await act(async () => {
    render(
      <Chat
        sessionId="session-1"
        title="Mug"
        sidebarOpen
        onShowSidebar={() => {}}
        onSent={() => {}}
        staff={staff}
        someoneElses={someoneElses}
      />,
    );
  });
  return { posted, called };
}

function panel() {
  return within(screen.getByRole("region", { name: "Your ads" }));
}

function bubble() {
  return panel().queryByRole("note");
}

function markFix() {
  return panel().getByRole("button", { name: "Mark a fix" });
}

test("the bubble and the lit button show before any play, with the approved words", async () => {
  await renderChat();
  const note = bubble();
  expect(note?.textContent).toBe(WORDS);
  expect(note?.dataset.area).toBe("Mark a fix pointer");
  expect(within(note!).getByText("Something wrong?").tagName).toBe("STRONG");
  expect(within(note!).getByText("Fixes are free.").tagName).toBe("EM");
  expect(markFix().classList.contains("fix-pointer-lit")).toBe(true);
  expect(markFix().dataset.area).toBe("Mark a fix pointer");
  // Download, Share and the video are all still there, above the bubble.
  expect(panel().getByLabelText(/video$/)).toBeTruthy();
});

test("the X ends it for that ad only and tells the server", async () => {
  const { posted } = await renderChat({ ads: [1, 2], pointed: [1, 2] });
  expect(panel().getByRole("tab", { name: "Ad 2" }).getAttribute("aria-selected")).toBe("true");

  await act(async () => {
    fireEvent.click(panel().getByRole("button", { name: "Close the Mark a fix tip" }));
  });
  expect(posted).toEqual([{ ad: 2, how: "closed" }]);
  expect(bubble()).toBeNull();
  expect(markFix().classList.contains("fix-pointer-lit")).toBe(false);

  fireEvent.click(panel().getByRole("tab", { name: "Ad 1" }));
  expect(bubble()?.textContent).toBe(WORDS);
  fireEvent.click(panel().getByRole("tab", { name: "Ad 2" }));
  expect(bubble()).toBeNull();
});

test("pressing Mark a fix ends it and still opens the fix panel", async () => {
  const { posted } = await renderChat();
  await act(async () => {
    fireEvent.click(markFix());
  });
  expect(posted).toEqual([{ ad: 1, how: "marked_fix" }]);
  expect(screen.getByRole("dialog")).toBeTruthy();
  expect(bubble()).toBeNull();
});

test("an ad the server does not point at shows nothing", async () => {
  await renderChat({ ads: [1, 2], pointed: [1] });
  expect(bubble()).toBeNull();
  expect(markFix().classList.contains("fix-pointer-lit")).toBe(false);
});

test("staff never ask and never see it", async () => {
  const { called } = await renderChat({ staff: true });
  expect(bubble()).toBeNull();
  expect(called.some((path) => path.endsWith("/fix-pointer/"))).toBe(false);
});

test("someone else's chat never asks and never sees it", async () => {
  const { called } = await renderChat({ someoneElses: true });
  expect(bubble()).toBeNull();
  expect(called.some((path) => path.endsWith("/fix-pointer/"))).toBe(false);
});
