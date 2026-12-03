import { act, cleanup, render, screen } from "@testing-library/react";
import { afterEach, expect, test, vi } from "vitest";
import { Chat } from "./Chat";
import type { Message } from "./api";

afterEach(() => {
  cleanup();
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

const asked = {
  seq: 1,
  role: "user",
  text: "Make a picture of the mug on a desk.",
  created_at: "2026-12-02T10:00:00Z",
  level: "",
  attachments: [],
  step: null,
  suggested_note: null,
} satisfies Message;

function picture(key: string, caption: string | null = null) {
  return { key, elapsed_seconds: 15, usual_seconds: 30, width: 720, height: 1280, caption };
}

function landed(seq: number, url: string, scene: number | null = null): Message {
  return {
    ...asked,
    seq,
    role: "agent",
    text: "",
    attachments: [{ kind: "picture", position: 1, url, scene, version: "" }],
  };
}

async function openChat() {
  vi.useFakeTimers({
    toFake: ["setTimeout", "clearTimeout", "setInterval", "clearInterval", "performance"],
  });
  const messages: Message[] = [asked];
  const progress = {
    active: [] as ReturnType<typeof picture>[],
    landed: [] as { key: string; seq: number }[],
  };
  const requests: URL[] = [];
  let nextPollFails = false;
  vi.stubGlobal("fetch", async (url: string) => {
    const path = new URL(url, "http://chat.example");
    if (!path.pathname.endsWith("/messages/")) return Response.json([]);
    requests.push(path);
    if (nextPollFails) {
      nextPollFails = false;
      return new Response(null, { status: 500 });
    }
    const after = Number(path.searchParams.get("after"));
    const keys = path.searchParams.get("picture_keys")?.split(",") ?? [];
    return Response.json(
      messages.filter(({ seq }) => seq > after),
      {
        headers: {
          "X-Picture-Progress": JSON.stringify({
            active: progress.active,
            landed: progress.landed.filter(({ key }) => keys.includes(key)),
          }),
        },
      },
    );
  });
  await act(async () => {
    render(
      <Chat
        sessionId="mug"
        title="Travel mug"
        sidebarOpen
        onShowSidebar={() => {}}
        onSent={() => {}}
      />,
    );
  });
  const nextPoll = async () => {
    await act(async () => vi.advanceTimersByTimeAsync(2000));
  };
  const refuseNextPoll = () => {
    nextPollFails = true;
  };
  return { messages, progress, requests, nextPoll, refuseNextPoll };
}

test("the picture frame starts from the server's age and gives way to one finished picture", async () => {
  const { messages, nextPoll, progress, requests, refuseNextPoll } = await openChat();
  expect(requests[0].searchParams.get("picture_progress")).toBe("1");
  expect(requests[0].searchParams.has("picture_keys")).toBe(false);
  expect(screen.queryByRole("progressbar")).toBeNull();

  progress.active = [picture("mug")];
  await nextPoll();
  const frame = screen.getByRole("progressbar", { name: "Making the picture" });
  expect(frame.getAttribute("aria-valuenow")).toBe("63");
  expect(frame.getAttribute("aria-valuetext")).toBe("about 63 percent");
  expect(screen.queryByRole("img", { name: /Picture the agent made/ })).toBeNull();

  await act(async () => vi.advanceTimersByTimeAsync(1000));
  expect(Number(frame.getAttribute("aria-valuenow"))).toBeGreaterThan(63);

  refuseNextPoll();
  await nextPoll();
  expect(screen.getByRole("progressbar")).toBe(frame);
  expect(requests.at(-1)?.searchParams.get("picture_keys")).toBe("mug");

  messages.push(landed(2, "/desk-mug.png"));
  progress.active = [];
  progress.landed = [{ key: "mug", seq: 2 }];
  await nextPoll();
  expect(requests.at(-1)?.searchParams.get("picture_keys")).toBe("mug");
  expect(screen.queryByRole("progressbar")).toBeNull();
  const [image] = screen.getAllByRole("img", { name: /Picture the agent made/ });
  expect(image.getAttribute("src")).toBe("/desk-mug.png");
  await nextPoll();
  expect(requests.at(-1)?.searchParams.has("picture_keys")).toBe(false);
});

test("scene picture frames keep their start order and settle independently", async () => {
  const { messages, nextPoll, progress, requests } = await openChat();
  progress.active = [
    picture("first-scene", "Ad 1 · Scene 1 picture"),
    picture("another-scene", "Ad 2 · Scene 1 picture"),
  ];
  await nextPoll();
  expect(screen.getAllByRole("progressbar")).toHaveLength(2);
  expect(
    screen
      .getByText("Ad 1 · Scene 1 picture")
      .compareDocumentPosition(screen.getByText("Ad 2 · Scene 1 picture")) &
      Node.DOCUMENT_POSITION_FOLLOWING,
  ).toBeTruthy();

  messages.push(landed(2, "/first-scene.png", 1));
  progress.active = [progress.active[1]];
  progress.landed = [{ key: "first-scene", seq: 2 }];
  await nextPoll();
  expect(requests.at(-1)?.searchParams.get("picture_keys")).toBe("first-scene,another-scene");
  expect(screen.getAllByRole("progressbar")).toHaveLength(1);
  expect(screen.getByText("Ad 2 · Scene 1 picture")).toBeTruthy();
  expect(screen.getAllByRole("img", { name: /Picture the agent made/ })).toHaveLength(1);
});

test("a picture that won't land leaves no progress bar or picture", async () => {
  const { nextPoll, progress } = await openChat();
  progress.active = [picture("mug")];
  await nextPoll();
  expect(screen.getByRole("progressbar", { name: "Making the picture" })).toBeTruthy();
  progress.active = [];
  await nextPoll();
  expect(screen.queryByRole("progressbar")).toBeNull();
  expect(screen.queryByRole("img", { name: /Picture the agent made/ })).toBeNull();
});
