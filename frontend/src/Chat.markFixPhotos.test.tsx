import { act, cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, expect, test, vi } from "vitest";
import { Chat } from "./Chat";
import type { Message } from "./api";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

function photo(name: string, type = "image/png") {
  return new File(["attachment"], name, { type });
}

async function openPanel() {
  const markedVideo: Message = {
    seq: 41,
    role: "agent",
    level: "",
    text: "",
    ad: 1,
    created_at: "2026-12-02T10:00:00Z",
    attachments: [
      {
        kind: "video",
        position: 5,
        scene: null,
        url: "/media/finished.mp4",
        scene_times: [
          { scene: 1, start: 0, end: 4 },
          { scene: 2, start: 4, end: 8 },
          { scene: 3, start: 8, end: 16 },
        ],
      },
    ],
    step: null,
    suggested_note: null,
  };
  const requests: RequestInit[] = [];
  let nextPreview = 0;
  const createPreview = vi.fn(() => `blob:fix-picture-${++nextPreview}`);
  const releasePreview = vi.fn();
  vi.stubGlobal(
    "URL",
    class extends URL {
      static createObjectURL = createPreview;
      static revokeObjectURL = releasePreview;
    },
  );
  vi.spyOn(HTMLMediaElement.prototype, "play").mockResolvedValue();
  vi.spyOn(HTMLMediaElement.prototype, "pause").mockImplementation(() => {});
  const conversation = [markedVideo];
  vi.stubGlobal("fetch", async (url: string, request?: RequestInit) => {
    const path = new URL(url, "http://test");
    if (path.pathname.endsWith("/scenes/")) return Response.json([]);
    if (path.pathname === "/api/sessions/session-1/messages/" && request?.method === "POST") {
      requests.push(request);
      const message: Message = {
        ...markedVideo,
        seq: 42,
        role: "user",
        text: "Marked fixes received.",
        attachments: [],
      };
      conversation.push(message);
      return Response.json({ message, session: { id: "session-1", name: "Mug" } });
    }
    const after = Number(path.searchParams.get("after") ?? 0);
    return Response.json(conversation.filter((message) => message.seq > after));
  });
  await act(async () => {
    render(
      <Chat
        sessionId="session-1"
        title="Mug"
        sidebarOpen
        onShowSidebar={() => {}}
        onSent={() => {}}
      />,
    );
  });
  fireEvent.click(
    within(screen.getByRole("region", { name: "Your ads" })).getByRole("button", {
      name: "Mark a fix",
    }),
  );
  const dialog = screen.getByRole("dialog", { name: "Your ad" });
  const panel = within(dialog);
  const video = panel.getByLabelText("Video to mark") as HTMLVideoElement;
  Object.defineProperty(video, "duration", { value: 16 });
  fireEvent.loadedMetadata(video);
  const field = panel.getByRole("textbox", { name: "What should change here?" });
  const add = panel.getByRole<HTMLButtonElement>("button", { name: "Add fix" });
  return { panel, video, field, add, requests, createPreview, releasePreview };
}

function pick(panel: ReturnType<typeof within>, ...files: File[]) {
  const input = panel.getByLabelText("Pictures for this fix") as HTMLInputElement;
  fireEvent.change(input, { target: { files } });
}

function paste(field: HTMLElement, files: File[], text = "") {
  return fireEvent.paste(field, { clipboardData: { files, getData: () => text } });
}

function mark(video: HTMLVideoElement, at: number) {
  video.currentTime = at;
  fireEvent.timeUpdate(video);
}

test("picking and pasting pictures shows previews, preserves pasted text, and limits each fix to three", async () => {
  const { panel, field, add, createPreview, releasePreview } = await openPanel();
  const button = panel.getByRole<HTMLButtonElement>("button", { name: "Add a picture" });
  const picker = panel.getByLabelText<HTMLInputElement>("Pictures for this fix");
  const openPicker = vi.spyOn(picker, "click").mockImplementation(() => {});
  expect(fireEvent.keyDown(button, { key: " " })).toBe(true);
  fireEvent.click(button);
  expect(openPicker).toHaveBeenCalledOnce();
  expect(picker.multiple).toBe(true);

  pick(panel, photo("real-mug.png"));
  expect(panel.getByRole("img", { name: "real-mug.png" })).toBeTruthy();
  expect(add.disabled).toBe(true);
  expect(paste(field, [photo("pasted.png")], "Show the real mug.")).toBe(true);
  fireEvent.change(field, { target: { value: "Show the real mug." } });
  expect(panel.getByRole("img", { name: "pasted.png" })).toBeTruthy();

  pick(panel, photo("third.png"), photo("fourth.png"));
  expect(button.disabled).toBe(true);
  expect(panel.getByText("Up to 3 pictures per fix.")).toBeTruthy();
  expect(panel.queryByRole("img", { name: "fourth.png" })).toBeNull();
  paste(field, [photo("overflow.png")]);
  expect(panel.queryByRole("img", { name: "overflow.png" })).toBeNull();
  expect(createPreview).toHaveBeenCalledTimes(3);

  fireEvent.click(panel.getByRole("button", { name: "Remove real-mug.png" }));
  expect(panel.queryByRole("img", { name: "real-mug.png" })).toBeNull();
  expect(panel.getByRole("img", { name: "pasted.png" })).toBeTruthy();
  expect(panel.getByRole("img", { name: "third.png" })).toBeTruthy();
  expect(releasePreview).toHaveBeenCalledWith("blob:fix-picture-1");
  expect(button.disabled).toBe(false);
  fireEvent.click(panel.getByRole("button", { name: "Remove third.png" }));
  fireEvent.click(add);
  const row = within(panel.getByRole("listitem"));
  expect(row.getByText("Show the real mug.")).toBeTruthy();
  expect(row.getByText("1 picture")).toBeTruthy();
});

test("a photo-only draft survives stepping and warns before leaving", async () => {
  const { panel, field, add, releasePreview } = await openPanel();
  pick(panel, photo("real-mug.png"));
  expect(add.disabled).toBe(true);
  fireEvent.click(panel.getByRole("button", { name: "Forward a tenth of a second" }));
  expect(panel.getByRole("img", { name: "real-mug.png" })).toBeTruthy();
  expect((field as HTMLTextAreaElement).value).toBe("");
  fireEvent.click(panel.getByRole("button", { name: "Close Mark a fix" }));
  const confirmation = within(screen.getByRole("alertdialog", { name: "Leave without sending?" }));
  expect(releasePreview).not.toHaveBeenCalled();
  fireEvent.click(confirmation.getByRole("button", { name: "Leave" }));
  expect(screen.queryByRole("dialog", { name: "Your ad" })).toBeNull();
  expect(releasePreview).toHaveBeenCalledExactlyOnceWith("blob:fix-picture-1");
});

test("videos and other file types do not enter a draft from either picker or paste", async () => {
  const { panel, field, createPreview } = await openPanel();
  const video = photo("turn.mp4", "video/mp4");
  const documentFile = photo("notes.txt", "text/plain");
  pick(panel, video, documentFile);
  paste(field, [video, documentFile]);
  expect(panel.queryByRole("img", { name: "turn.mp4" })).toBeNull();
  expect(panel.queryByRole("img", { name: "notes.txt" })).toBeNull();
  expect(createPreview).not.toHaveBeenCalled();
});

test("send puts pictures beside their chronologically sorted fixes, dropping any removed fix", async () => {
  const { panel, video, field, add, requests, releasePreview } = await openPanel();
  mark(video, 9);
  pick(panel, photo("front.png"), photo("side.png"));
  fireEvent.change(field, { target: { value: "  Match the real mug.  " } });
  fireEvent.click(add);

  mark(video, 3);
  pick(panel, photo("discarded.png"));
  fireEvent.change(field, { target: { value: "Discard this fix." } });
  fireEvent.click(add);
  fireEvent.click(panel.getByRole("button", { name: "Remove fix: Discard this fix." }));
  expect(releasePreview).toHaveBeenCalledWith("blob:fix-picture-3");

  mark(video, 5);
  fireEvent.change(field, { target: { value: "Use a steadier shot." } });
  fireEvent.click(add);
  expect(within(panel.getAllByRole("listitem")[1]).getByText("2 pictures")).toBeTruthy();
  expect(releasePreview.mock.calls.flat()).toEqual(["blob:fix-picture-3"]);

  await act(async () => fireEvent.click(panel.getByRole("button", { name: "Send 2 fixes" })));
  expect(requests).toHaveLength(1);
  const body = requests[0].body;
  expect(body).toBeInstanceOf(FormData);
  const form = body as FormData;
  expect(form.getAll("photos").map((file) => (file as File).name)).toEqual([
    "front.png",
    "side.png",
  ]);
  expect(form.getAll("photo_fixes")).toEqual(["2", "2"]);
  expect(form.getAll("videos")).toEqual([]);
  expect(JSON.parse(String(form.get("fixes")))).toEqual({
    video: { message: 41, position: 5 },
    fixes: [
      { at: 5, words: "Use a steadier shot.", boxes: [] },
      { at: 9, words: "  Match the real mug.  ", boxes: [] },
    ],
  });
  expect(screen.queryByRole("dialog", { name: "Your ad" })).toBeNull();
  expect(releasePreview.mock.calls.flat().sort()).toEqual([
    "blob:fix-picture-1",
    "blob:fix-picture-2",
    "blob:fix-picture-3",
  ]);
});
