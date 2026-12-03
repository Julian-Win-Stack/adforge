import { cleanup, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, test, vi } from "vitest";
import { Chat } from "./Chat";
import type { Message } from "./api";

const FIX_WORDS = ["Make the knit easier to see.", "Add a cup of tea on the side table."];
const PLAIN_LINES = `1. 0:05, scene 2: ${FIX_WORDS[0]}\n2. 0:09, scene 3: ${FIX_WORDS[1]}`;
const FRAME = "/files/marked-frame.png";
const PHOTO = "/files/owner-photo.png";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

function ownerMessage(text: string): Message {
  return {
    seq: 1,
    role: "user",
    level: "",
    text,
    created_at: "2026-12-02T10:00:00Z",
    attachments: [],
    step: null,
    suggested_note: null,
  };
}

function fixesMessage() {
  return {
    ...ownerMessage(PLAIN_LINES),
    attachments: [
      { position: 4, kind: "picture" as const, url: PHOTO, scene: null, note_scene: 2 },
    ],
    fixes: {
      video: { label: "Ad 2", finished_ad: true, ad: 2, scene: null, length: 16, newest: true },
      fixes: [
        {
          number: 1,
          at: 5.1,
          scene: 2,
          boxes: [{ x: 0.53, y: 0.42, w: 0.37, h: 0.3 }],
          words: FIX_WORDS[0],
          picture: FRAME,
          photos: [4],
        },
        {
          number: 2,
          at: 9.2,
          scene: 3,
          boxes: [],
          words: FIX_WORDS[1],
          picture: null,
          photos: [],
        },
      ],
    },
  };
}

function showChat(message: Message, readUpTo = message.seq) {
  let removed = false;
  const remove = vi.fn();
  vi.stubGlobal("fetch", async (url: string, request?: RequestInit) => {
    if (request?.method === "DELETE") {
      remove(url);
      removed = true;
      return new Response(null, { status: 204 });
    }
    const path = new URL(url, "http://chat.test");
    const after = Number(path.searchParams.get("after") ?? 0);
    return Response.json(
      !removed && path.pathname.endsWith("/messages/") && after < message.seq ? [message] : [],
      { headers: { "X-Producer-Read-Up-To": String(readUpTo) } },
    );
  });
  render(
    <Chat sessionId="mugs" title="Mugs" sidebarOpen onShowSidebar={() => {}} onSent={() => {}} />,
  );
  return remove;
}

test("shows each marked moment and its own photo instead of the plain lines", async () => {
  showChat(fixesMessage());

  await screen.findByText("2 fixes on Ad 2");
  const bubble = within(screen.getByRole("listitem", { name: "Your message" }));
  const rows = bubble.getAllByRole("listitem");
  expect(rows.map((row) => row.textContent)).toEqual([
    `Scene 2 · 0:05${FIX_WORDS[0]}`,
    `Scene 3 · 0:09${FIX_WORDS[1]}`,
  ]);
  expect(bubble.queryByText(/1\. 0:05, scene 2/)).toBeNull();

  const first = within(rows[0]);
  const frame = first.getByRole("link", { name: "Marked frame for fix 1" });
  expect(frame.getAttribute("href")).toBe(FRAME);
  expect(frame.getAttribute("target")).toBe("_blank");
  expect(first.getByRole("img", { name: "Photo you attached (4)" }).getAttribute("src")).toBe(
    PHOTO,
  );
  expect(bubble.getAllByRole("img", { name: "Photo you attached (4)" })).toHaveLength(1);
  expect(within(rows[1]).queryByRole("img")).toBeNull();
  expect(rows[1].firstElementChild?.className).toBe(rows[0].firstElementChild?.className);
});

test("names an earlier video and draws a moment outside the scenes with just its time", async () => {
  const { fixes, ...message } = fixesMessage();
  const earlier = {
    ...message,
    attachments: [],
    fixes: {
      video: { ...fixes.video, newest: false },
      fixes: [{ ...fixes.fixes[1], number: 1, scene: null }],
    },
  };
  showChat(earlier);

  expect(await screen.findByText("1 fix on Ad 2 · earlier version")).toBeTruthy();
  expect(screen.getByText("0:09")).toBeTruthy();
  expect(screen.queryByText("Scene 3 · 0:09")).toBeNull();
});

test("names the clip a fix was marked on", async () => {
  const { fixes, ...message } = fixesMessage();
  const clip = {
    ...message,
    attachments: [],
    fixes: {
      video: {
        label: "Scene 3 clip",
        finished_ad: false,
        ad: 1,
        scene: 3,
        length: 10,
        newest: true,
      },
      fixes: [{ ...fixes.fixes[1], number: 1 }],
    },
  };
  showChat(clip);

  expect(await screen.findByText("1 fix on Scene 3 clip")).toBeTruthy();
  expect(screen.getByText("Scene 3 · 0:09")).toBeTruthy();
});

test("a waiting fixes message shows its moments and can be removed", async () => {
  const remove = showChat(fixesMessage(), 0);

  await screen.findByText("2 fixes on Ad 2");
  expect(screen.getByText("Waiting for the agent")).toBeTruthy();
  expect(screen.getByText("Scene 2 · 0:05")).toBeTruthy();
  expect(screen.queryByRole("button", { name: "Edit waiting message" })).toBeNull();

  await userEvent.click(screen.getByRole("button", { name: "Remove waiting message" }));
  expect(remove).toHaveBeenCalledWith("/api/sessions/mugs/messages/1/");
  expect(screen.queryByText("2 fixes on Ad 2")).toBeNull();
});

test.each([{}, { fixes: null }])(
  "ordinary owner words keep their bubble with %j",
  async (extra) => {
    showChat({ ...ownerMessage("Please keep the handle in view."), ...extra });

    expect(await screen.findByText("Please keep the handle in view.")).toBeTruthy();
  },
);
