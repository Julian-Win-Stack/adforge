import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { apiFetch } from "./api";
import { App } from "./App";
import { DownloadVideo } from "./DownloadVideo";
import { LimitStop } from "./FreeAdsStop";
import { OfferBox } from "./OfferBox";
import {
  forgetForTests,
  sharedVideoTaken,
  showChat,
  startRecording,
  startSharedRecording,
} from "./pageSeen";

// The page's own record of what a shop owner does (spec #1766, ticket #1769).

type Sent = { url: string; body: SeenBody; keepalive?: boolean };
type SeenBody = {
  page: string;
  visible: boolean;
  width: number;
  session: string | null;
  viewer: string;
  rows: Record<string, unknown>[];
};

let stop: (() => void) | null = null;

beforeEach(() => {
  vi.useFakeTimers();
});

afterEach(() => {
  stop?.();
  stop = null;
  forgetForTests();
  cleanup();
  setVisibility("visible");
  window.history.replaceState(null, "", "/");
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

/** A server that answers every call; it keeps the recording calls it got. */
function serve({
  fail = () => false,
  status = 502,
}: { fail?: () => boolean; status?: number } = {}) {
  const sent: Sent[] = [];
  vi.stubGlobal("fetch", async (url: string, init?: RequestInit) => {
    if (url.endsWith("/seen/")) {
      if (fail()) return new Response("", { status });
      sent.push({
        url,
        body: JSON.parse(init!.body as string) as SeenBody,
        keepalive: init?.keepalive,
      });
      return new Response(null, { status: 204 });
    }
    return Response.json({});
  });
  return sent;
}

function setVisibility(state: DocumentVisibilityState) {
  Object.defineProperty(document, "visibilityState", { configurable: true, get: () => state });
}

/** Everything told but the page load itself, which every recording starts with. */
const rows = (sent: Sent[]) =>
  sent.flatMap((call) => call.body.rows).filter((row) => row.kind !== "page_loaded");

/** Lets the queued rows go out: the 5 s flush, and the fake server's answer. */
async function flush() {
  await act(async () => {
    await vi.advanceTimersByTimeAsync(5000);
  });
}

test("a click on a button sends its name, role and area", async () => {
  const sent = serve();
  render(
    <section data-area="Your ads panel">
      <button type="button" aria-label="Close panel">
        x
      </button>
    </section>,
  );
  stop = startRecording();

  fireEvent.click(screen.getByRole("button", { name: "Close panel" }));
  await flush();

  expect(rows(sent)).toEqual([
    expect.objectContaining({
      kind: "click",
      name: "Close panel",
      role: "button",
      area: "Your ads panel",
      control: true,
    }),
  ]);
  expect(sent[0].url).toBe("/api/seen/");
  // The same id a shared video's page sends, so staff see who watched and then came in.
  expect(sent[0].body.viewer).toBe(window.localStorage.getItem("adforge.watcher"));
});

test("a press on plain words sends them with control false", async () => {
  const sent = serve();
  render(
    <section data-area="Chat">
      <p>Sisters with matching knot rings</p>
    </section>,
  );
  stop = startRecording();

  fireEvent.click(screen.getByText("Sisters with matching knot rings"));
  await flush();

  expect(rows(sent)).toEqual([
    expect.objectContaining({
      kind: "click",
      name: "Sisters with matching knot rings",
      role: "",
      area: "Chat",
      control: false,
    }),
  ]);
});

test("a press inside a dialog names the dialog by its title", async () => {
  const sent = serve();
  render(
    <div role="dialog" aria-labelledby="pricing-title">
      <h2 id="pricing-title">Pricing</h2>
      <button type="button">Save my card</button>
    </div>,
  );
  stop = startRecording();

  fireEvent.click(screen.getByText("Save my card"));
  await flush();

  expect(rows(sent)).toEqual([
    expect.objectContaining({ name: "Save my card", role: "button", area: "Pricing" }),
  ]);
});

test("typing sends one row with the box's label, and never a typed character", async () => {
  const sent = serve();
  render(
    <form data-area="Message box">
      <textarea aria-label="Message" />
      <label>
        Password
        <input type="password" />
      </label>
    </form>,
  );
  stop = startRecording();
  const message = screen.getByRole("textbox", { name: "Message" });
  const password = screen.getByLabelText("Password");

  for (const text of ["Q", "Qz", "Qzx"]) fireEvent.input(message, { target: { value: text } });
  fireEvent.click(message);
  for (const text of ["W", "Wj"]) fireEvent.input(password, { target: { value: text } });
  fireEvent.click(password);
  await flush();

  const typed = rows(sent).filter((row) => row.kind === "typing");
  expect(typed).toEqual([
    expect.objectContaining({ name: "Message", area: "Message box" }),
    expect.objectContaining({ name: "Password", area: "Message box" }),
  ]);
  const everything = JSON.stringify(sent.map((call) => call.body));
  expect(everything).not.toMatch(/Qz|Wj|"Q"|"W"/);
  expect(rows(sent).filter((row) => row.kind === "click")).toEqual([
    expect.objectContaining({ name: "Message", role: "textbox" }),
    expect.objectContaining({ name: "Password", role: "textbox" }),
  ]);
});

test("typing again in the same box after a minute's quiet sends another row", async () => {
  const sent = serve();
  render(<input aria-label="Product link" />);
  stop = startRecording();
  const box = screen.getByRole("textbox");

  fireEvent.input(box, { target: { value: "h" } });
  await act(async () => {
    await vi.advanceTimersByTimeAsync(59_000);
  });
  fireEvent.input(box, { target: { value: "ht" } });
  await act(async () => {
    await vi.advanceTimersByTimeAsync(60_000);
  });
  fireEvent.input(box, { target: { value: "htt" } });
  await flush();

  const typed = rows(sent).filter((row) => row.kind === "typing");
  expect(new Set(typed.map((row) => row.id)).size).toBe(2);
});

test("a failed apiFetch call sends a failed_call with the server's words", async () => {
  const sent: Sent[] = [];
  vi.stubGlobal("fetch", async (url: string, init?: RequestInit) => {
    if (url === "/api/seen/") {
      sent.push({ url, body: JSON.parse(init!.body as string) as SeenBody });
      return new Response(null, { status: 204 });
    }
    if (url.startsWith("/api/sessions/chat-1/messages/")) {
      return Response.json({ detail: "The agent is still working." }, { status: 409 });
    }
    throw new TypeError("Failed to fetch");
  });
  stop = startRecording();

  await apiFetch("/api/sessions/chat-1/messages/?after=3", { method: "POST", body: "{}" });
  vi.advanceTimersByTime(10);
  await expect(apiFetch("/api/sessions/")).rejects.toThrow();
  await flush();

  expect(rows(sent)).toEqual([
    expect.objectContaining({
      kind: "failed_call",
      method: "POST",
      path: "/api/sessions/chat-1/messages/",
      status: 409,
      said: "The agent is still working.",
    }),
    expect.objectContaining({
      kind: "failed_call",
      method: "GET",
      path: "/api/sessions/",
      status: 0,
    }),
  ]);
});

test("a refusal's code rides on its failed_call", async () => {
  const sent: Sent[] = [];
  vi.stubGlobal("fetch", async (url: string, init?: RequestInit) => {
    if (url === "/api/seen/") {
      sent.push({ url, body: JSON.parse(init!.body as string) as SeenBody });
      return new Response(null, { status: 204 });
    }
    return Response.json(
      { detail: "You've used all your ads.", code: "ad_limit" },
      { status: 403 },
    );
  });
  stop = startRecording();

  await apiFetch("/api/sessions/chat-1/messages/", { method: "POST" });
  await flush();

  expect(rows(sent)).toEqual([
    expect.objectContaining({ kind: "failed_call", status: 403, code: "ad_limit" }),
  ]);
});

test("one of our videos failing to load sends video_failed once; another site's none", async () => {
  const sent = serve();
  render(
    <>
      <video aria-label="Ad" src="/media/sessions/s1/ad.mp4" />
      <video aria-label="Elsewhere" src="https://example.com/clip.mp4" />
    </>,
  );
  stop = startRecording();

  fireEvent(screen.getByLabelText("Ad"), new Event("error"));
  fireEvent(screen.getByLabelText("Ad"), new Event("error"));
  fireEvent(screen.getByLabelText("Elsewhere"), new Event("error"));
  await flush();

  expect(rows(sent).filter((row) => row.kind === "video_failed")).toEqual([
    expect.objectContaining({ video: "/media/sessions/s1/ad.mp4" }),
  ]);
});

test("the out-of-ads stop box sends out_of_ads_shown once per chat", async () => {
  const sent = serve();
  const limit = { left: 0, free_left: 0, asked: false, paused: false, free_ads: 3 };
  showChat("chat-1");
  stop = startRecording();

  const { rerender } = render(<LimitStop limit={limit} />);
  rerender(<LimitStop limit={{ ...limit }} />);
  cleanup();
  render(<LimitStop limit={limit} />);
  await flush();

  expect(rows(sent).filter((row) => row.kind === "out_of_ads_shown")).toEqual([
    expect.objectContaining({ session: "chat-1" }),
  ]);
});

/** A video whose time and length the test sets, as jsdom plays nothing. */
function fakeVideo(video: HTMLVideoElement, length: number) {
  let time = 0;
  let paused = true;
  Object.defineProperty(video, "paused", { configurable: true, get: () => paused });
  Object.defineProperty(video, "duration", { configurable: true, get: () => length });
  Object.defineProperty(video, "currentTime", {
    configurable: true,
    get: () => time,
    set: (value: number) => (time = value),
  });
  return (at: number, event?: string) => {
    time = at;
    if (event) paused = event !== "play";
    fireEvent(video, new Event(event ?? "timeupdate"));
  };
}

test("play, pause and ended send one play id with the furthest second", async () => {
  const sent = serve();
  render(<video aria-label="Ad" src="/media/sessions/s1/ad.mp4" />);
  stop = startRecording();
  const at = fakeVideo(screen.getByLabelText("Ad"), 19);

  at(0, "play");
  await flush();
  at(8.2);
  at(3, "pause");
  await flush();
  at(3, "play");
  at(19, "ended");
  await flush();

  const played = rows(sent).filter((row) => row.kind === "play");
  expect(new Set(played.map((row) => row.play)).size).toBe(1);
  expect(played[0]).toMatchObject({
    video: "/media/sessions/s1/ad.mp4",
    from: 0,
    furthest: 0,
    length: 19,
    ended: false,
  });
  expect(played.at(-1)).toMatchObject({ furthest: 19, ended: true });
  expect(played.some((row) => row.furthest === 8.2 && row.ended === false)).toBe(true);
});

test("a video from anywhere else, or one that never plays, makes no play row", async () => {
  const sent = serve();
  render(
    <>
      <video aria-label="Elsewhere" src="https://example.com/clip.mp4" />
      <video aria-label="Thumbnail" src="/media/sessions/s1/ad.mp4" muted />
    </>,
  );
  stop = startRecording();

  fireEvent(screen.getByLabelText("Elsewhere"), new Event("play"));
  await flush();

  expect(rows(sent).filter((row) => row.kind === "play")).toEqual([]);
});

test("a download link the browser took is a plain click and a download", async () => {
  const sent = serve();
  render(
    <section data-area="Your ads panel">
      <DownloadVideo url="/media/sessions/s1/ad.mp4" early={false} />
    </section>,
  );
  stop = startRecording();

  fireEvent.click(screen.getByText("Download"));
  await flush();

  expect(rows(sent)).toEqual([
    expect.objectContaining({
      kind: "click",
      name: "Download",
      role: "link",
      area: "Your ads panel",
    }),
    expect.objectContaining({
      kind: "download",
      how: "link",
      name: "Download",
      area: "Your ads panel",
      video: "/media/sessions/s1/ad.mp4",
    }),
  ]);
  expect(rows(sent)[0]).not.toHaveProperty("download");
});

/** An IntersectionObserver the test drives: `show(ratio)` tells every watcher. */
function fakeScreen() {
  const watchers: { report: IntersectionObserverCallback; elements: Element[] }[] = [];
  class Watcher {
    elements: Element[] = [];
    constructor(readonly report: IntersectionObserverCallback) {
      watchers.push(this);
    }
    observe(element: Element) {
      this.elements.push(element);
    }
    unobserve(element: Element) {
      this.elements = this.elements.filter((one) => one !== element);
    }
    disconnect() {
      this.elements = [];
    }
  }
  vi.stubGlobal("IntersectionObserver", Watcher);
  return (ratio: number) =>
    act(() => {
      for (const watcher of watchers) {
        watcher.report(
          watcher.elements.map(
            (target) => ({ target, isIntersecting: ratio > 0, intersectionRatio: ratio }) as never,
          ),
          watcher as never,
        );
      }
    });
}

const offer = {
  founderNote: "",
  lines: ["Founding offer", "Ten ads|a month"],
  button: "Save my card",
  smallPrint: "",
  termsUrl: "/terms",
};

test("the offer box half on screen sends offer_seen once per place and chat", async () => {
  const sent = serve();
  const show = fakeScreen();
  render(<OfferBox {...offer} seenAs="stop" />);
  showChat("chat-1");
  stop = startRecording();

  show(0.2);
  show(0.6);
  show(1);
  await flush();

  expect(rows(sent).filter((row) => row.kind === "offer_seen")).toEqual([
    expect.objectContaining({ where: "stop", session: "chat-1" }),
  ]);
});

test("the Offer page's preview of the offer sends no offer_seen", async () => {
  const sent = serve();
  const show = fakeScreen();
  render(<OfferBox {...offer} />);
  stop = startRecording();

  show(1);
  await flush();

  expect(rows(sent).filter((row) => row.kind === "offer_seen")).toEqual([]);
});

test("a chat shown at load and each change of chat send chat_shown", async () => {
  const sent = serve();
  showChat("chat-1");
  stop = startRecording();
  showChat("chat-1");
  showChat("chat-2");
  showChat(null);
  await flush();

  expect(rows(sent).filter((row) => row.kind === "chat_shown")).toEqual([
    expect.objectContaining({ session: "chat-1" }),
    expect.objectContaining({ session: "chat-2" }),
  ]);
  expect(sent[0].body).toMatchObject({ visible: true, session: "chat-1" });
});

test("the page pings every 30 s while visible, and ago_ms says how long ago a row was", async () => {
  const sent = serve();
  render(<button type="button">Pause</button>);
  stop = startRecording();
  await act(async () => {
    await vi.advanceTimersByTimeAsync(0);
  });
  expect(sent).toHaveLength(1);

  fireEvent.click(screen.getByText("Pause"));
  await act(async () => {
    await vi.advanceTimersByTimeAsync(1000);
  });
  expect(sent).toHaveLength(1);
  await act(async () => {
    await vi.advanceTimersByTimeAsync(4000);
  });
  expect(sent).toHaveLength(2);
  expect(sent[1].body.rows[0].ago_ms).toBe(5000);

  await act(async () => {
    await vi.advanceTimersByTimeAsync(30_000);
  });
  expect(sent.length).toBe(3);
  expect(sent[2].body).toMatchObject({ visible: true, rows: [] });
});

test("hiding the tab sends visible false at once, and nothing after until it comes back", async () => {
  const sent = serve();
  render(<button type="button">Pause</button>);
  stop = startRecording();
  await act(async () => {
    await vi.advanceTimersByTimeAsync(0);
  });
  fireEvent.click(screen.getByText("Pause"));

  setVisibility("hidden");
  fireEvent(document, new Event("visibilitychange"));
  fireEvent(window, new Event("pagehide"));
  await act(async () => {
    await vi.advanceTimersByTimeAsync(0);
  });
  expect(sent).toHaveLength(3);
  expect(sent[1].body).toMatchObject({ visible: false, left: "hidden" });
  expect(sent[1].keepalive).toBe(true);
  expect(sent[1].body.rows).toEqual([expect.objectContaining({ name: "Pause" })]);
  expect(sent[2].body).toMatchObject({ visible: false, left: "closed", rows: [] });

  fireEvent.click(screen.getByText("Pause"));
  await act(async () => {
    await vi.advanceTimersByTimeAsync(120_000);
  });
  expect(sent).toHaveLength(3);

  setVisibility("visible");
  fireEvent(document, new Event("visibilitychange"));
  await act(async () => {
    await vi.advanceTimersByTimeAsync(0);
  });
  expect(sent).toHaveLength(4);
  expect(sent[3].body).toMatchObject({
    visible: true,
    rows: [expect.objectContaining({ name: "Pause" })],
  });
});

test("a play still going is reported with how far it got when the tab is hidden", async () => {
  const sent = serve();
  render(<video aria-label="Ad" src="/media/sessions/s1/ad.mp4" />);
  stop = startRecording();
  const at = fakeVideo(screen.getByLabelText("Ad"), 19);
  at(0, "play");
  at(6.5);

  setVisibility("hidden");
  fireEvent(document, new Event("visibilitychange"));
  await act(async () => {
    await vi.advanceTimersByTimeAsync(0);
  });

  expect(sent.at(-1)!.body.rows).toEqual([
    expect.objectContaining({ kind: "play", furthest: 6.5, ended: false }),
  ]);
});

test("a failed send keeps its rows for the next", async () => {
  let failing = true;
  const sent = serve({ fail: () => failing });
  render(<button type="button">Pause</button>);
  stop = startRecording();
  fireEvent.click(screen.getByText("Pause"));
  await flush();
  expect(sent).toEqual([]);

  failing = false;
  await act(async () => {
    await vi.advanceTimersByTimeAsync(30_000);
  });
  expect(rows(sent)).toEqual([expect.objectContaining({ name: "Pause" })]);
});

test.each([400, 413])("rows the server refuses with %i go, and never come back", async (status) => {
  let failing = true;
  const sent = serve({ fail: () => failing, status });
  render(<button type="button">Pause</button>);
  stop = startRecording();
  fireEvent.click(screen.getByText("Pause"));
  await flush();

  failing = false;
  await act(async () => {
    await vi.advanceTimersByTimeAsync(30_000);
  });
  expect(rows(sent)).toEqual([]);
});

test("a picked file's name is in no row, also when a refusal says it", async () => {
  const sent = serve();
  render(
    <>
      <input type="file" aria-label="Photos" />
      <p>my-ring.png is over 5 MB.</p>
    </>,
  );
  stop = startRecording();
  fireEvent.change(screen.getByLabelText("Photos"), {
    target: { files: [new File(["x"], "my-ring.png", { type: "image/png" })] },
  });
  fireEvent.click(screen.getByText(/over 5 MB/));
  await flush();

  expect(JSON.stringify(sent)).not.toContain("my-ring");
  expect(rows(sent)).toContainEqual(expect.objectContaining({ name: "a file is over 5 MB." }));
});

test("a shared video's page sends its plays, downloads and presses, to the link's address", async () => {
  const sent = serve();
  render(
    <main data-area="Shared video page">
      <video aria-label="Shared video" src="/shared/code-1/video.mp4" />
      <a href="/shared/code-1/video.mp4" download="video.mp4">
        Download
      </a>
      <button type="button">Play</button>
    </main>,
  );
  stop = startSharedRecording("code-1");
  await act(async () => {
    await vi.advanceTimersByTimeAsync(0);
  });
  expect(sent).toEqual([]);

  // A tap alone isn't a download: the phone's share menu can still be closed.
  const link = screen.getByText("Download");
  link.addEventListener("click", (event) => event.preventDefault());
  fireEvent.click(link);
  fireEvent.click(screen.getByText("Play"));
  fireEvent.input(document.body);
  fakeVideo(screen.getByLabelText("Shared video"), 19)(0, "play");
  sharedVideoTaken("/shared/code-1/video.mp4");
  await flush();

  expect(sent.map((call) => call.url)).toEqual(["/api/shared/code-1/seen/"]);
  expect(rows(sent)).toEqual([
    expect.objectContaining({ kind: "play", video: "/shared/code-1/video.mp4" }),
    expect.objectContaining({ kind: "click", download: "/shared/code-1/video.mp4" }),
    expect.objectContaining({ kind: "click", name: "Play", area: "Shared video page" }),
  ]);
});

/** The app opened with the server saying who is signed in. */
function openApp(account: Record<string, unknown>) {
  const asked: string[] = [];
  vi.stubGlobal("fetch", async (url: string) => {
    asked.push(url);
    if (url === "/api/auth/me/") return Response.json(account);
    if (url === "/api/auth/offer/" || url.startsWith("/api/sessions/?")) return Response.json({});
    return Response.json([]);
  });
  render(<App />);
  return asked;
}

test.each([
  ["a shop the server says not to record", { is_staff: false, records_activity: false }],
  ["staff", { is_staff: true, records_activity: true }],
  ["an older server that doesn't say", { is_staff: false }],
])("nothing is sent for %s", async (_who, account) => {
  const asked = openApp({ email: "shop@example.com", ...account });
  await act(async () => {
    await vi.advanceTimersByTimeAsync(0);
  });
  fireEvent.click(document.body);
  await act(async () => {
    await vi.advanceTimersByTimeAsync(60_000);
  });

  expect(asked).toContain("/api/auth/me/");
  expect(asked.filter((url) => url.includes("/seen/"))).toEqual([]);
});

test("a shop the server says to record is recorded from the app's first load", async () => {
  const asked = openApp({ email: "shop@example.com", is_staff: false, records_activity: true });
  await act(async () => {
    await vi.advanceTimersByTimeAsync(0);
  });

  expect(asked).toContain("/api/seen/");
});

test("a shared video's page sends its viewer id, one press of play per video and a failed load", async () => {
  window.localStorage.setItem("adforge.watcher", "viewer-1");
  const sent = serve();
  render(
    <main data-area="Shared video page">
      <div className="play-through-frame">
        <video aria-label="Shared video" src="/shared/code-1/video.mp4" />
        <button type="button" aria-label="Play video">
          Play
        </button>
      </div>
    </main>,
  );
  stop = startSharedRecording("code-1");

  const play = screen.getByRole("button", { name: "Play video" });
  fireEvent.click(play);
  fireEvent.click(play);
  const video = screen.getByLabelText("Shared video");
  fireEvent.error(video);
  fireEvent.error(video);
  await flush();

  expect(sent.map((call) => call.body)).toEqual([expect.objectContaining({ viewer: "viewer-1" })]);
  expect(rows(sent)).toEqual([
    expect.objectContaining({ kind: "pressed", video: "/shared/code-1/video.mp4" }),
    expect.objectContaining({ kind: "video_failed", video: "/shared/code-1/video.mp4" }),
  ]);
});

test("where the browser refuses storage, the viewer id lasts the page load", async () => {
  vi.spyOn(Storage.prototype, "getItem").mockImplementation(() => {
    throw new Error("refused");
  });
  const { viewerId } = await import("./pageSeen");

  const first = viewerId();
  expect(first).toMatch(/^[A-Za-z0-9-]{8,64}$/);
  expect(viewerId()).toBe(first);
  vi.restoreAllMocks();
});

test("a shared video playing a saved copy is still reported by its real address", async () => {
  const sent = serve();
  render(
    <div className="play-through-frame">
      <video
        aria-label="Shared video"
        src="blob:http://x/123"
        data-video="/shared/code-1/video.mp4"
      />
      <button type="button" aria-label="Play video">
        Play
      </button>
    </div>,
  );
  stop = startSharedRecording("code-1");

  fireEvent.click(screen.getByRole("button", { name: "Play video" }));
  fakeVideo(screen.getByLabelText("Shared video"), 19)(0, "play");
  await flush();

  expect(rows(sent)).toEqual([
    expect.objectContaining({ kind: "pressed", video: "/shared/code-1/video.mp4" }),
    expect.objectContaining({ kind: "play", video: "/shared/code-1/video.mp4" }),
  ]);
});
