import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { Chat } from "./Chat";
import type { Attachment, Message, SentList } from "./api";
import { ownerFootageLine } from "./ChatAttachment";
import { sentListFixture } from "./sentListFixture";

beforeEach(() => {
  vi.spyOn(HTMLMediaElement.prototype, "pause").mockImplementation(() => {});
});

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

function message(seq: number, attachments: Attachment[]): Message {
  return {
    seq,
    role: "agent",
    level: "",
    text: `Scene ${seq} is ready.`,
    created_at: "2026-12-11T11:00:00Z",
    attachments,
    step: null,
    suggested_note: null,
  };
}

function clip(scene: number, sent: SentList): Attachment {
  return { position: scene, kind: "video", url: `/c${scene}.mp4`, scene, version: "v1", sent };
}

const FOOTAGE: SentList = {
  owner_footage: { video: 1, start: 12, end: 14, part: "middle", sound: false },
};

function showChat(messages: Message[]) {
  vi.stubGlobal("fetch", async (url: string) => {
    const path = new URL(url, "http://chat.test");
    if (path.pathname.endsWith("/scenes/")) return Response.json([]);
    const after = Number(path.searchParams.get("after") ?? 0);
    return Response.json(messages.filter((row) => row.seq > after));
  });
  render(
    <Chat
      sessionId="manta"
      title="Manta ad"
      sidebarOpen
      onShowSidebar={() => {}}
      onSent={() => {}}
    />,
  );
}

test("an owner footage clip says in the owner's words what plays; a normal clip says nothing more", async () => {
  showChat([message(1, [clip(1, FOOTAGE)]), message(2, [clip(2, sentListFixture())])]);

  const line = await screen.findByText(
    "Your video 1 · 0:12 to 0:14 · middle of the picture · sound off",
  );
  expect(line.closest("figcaption")?.querySelector(".chat-media-name")?.textContent).toBe(
    "Scene 1 clip",
  );
  expect(screen.getAllByText(/^Your video/)).toHaveLength(1);
  expect(screen.getByText("Scene 2 clip")).toBeTruthy();
});

test("the line follows the seconds, the part and the sound it was given", () => {
  expect(ownerFootageLine({ video: 2, start: 63.5, end: 66, part: "left side", sound: true })).toBe(
    "Your video 2 · 1:03.5 to 1:06 · left side of the picture · sound on",
  );
  expect(
    ownerFootageLine({ video: 1, start: 0, end: 4, part: "top of the picture", sound: false }),
  ).toBe("Your video 1 · 0:00 to 0:04 · top of the picture · sound off");
  expect(ownerFootageLine({ video: 1, start: 1, end: 2, part: "center", sound: false })).toBe(
    "Your video 1 · 0:01 to 0:02 · middle of the picture · sound off",
  );
  expect(ownerFootageLine({ video: 1, start: 1, end: 2, part: "0.2", sound: false })).toBe(
    "Your video 1 · 0:01 to 0:02 · left side of the picture · sound off",
  );
});
