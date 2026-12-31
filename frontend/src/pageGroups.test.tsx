import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { apiFetch, type Attachment, type PlanCard } from "./api";
import { AttachmentView } from "./ChatAttachment";
import { cutPath } from "./pagePaths";
import { forgetForTests, showChat, startRecording } from "./pageSeen";
import { Thumb } from "./photos";
import { PlanCardView } from "./PlanCard";

// What the page records of a shop's presses, typing, looking, pages and problems (spec #2138,
// ticket #2141), told by what it sends.

type Told = Record<string, unknown> & { kind: string; id: string; ago_ms: number };
type Body = Record<string, unknown> & { rows: Told[] };

let stop: (() => void) | null = null;
let online = true;

beforeEach(() => {
  vi.useFakeTimers();
  window.localStorage.clear();
  online = true;
});

afterEach(() => {
  stop?.();
  stop = null;
  forgetForTests();
  cleanup();
  setVisibility("visible");
  window.history.replaceState(null, "", "/");
  vi.restoreAllMocks();
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

function setVisibility(state: DocumentVisibilityState) {
  Object.defineProperty(document, "visibilityState", { configurable: true, get: () => state });
}

/** A server that takes every report while `online`; `answer` serves every other call. */
function serve(answer: () => Response | Promise<Response> = () => Response.json({})) {
  const sent: Body[] = [];
  vi.stubGlobal("fetch", async (url: string, init?: RequestInit) => {
    if (!url.endsWith("/seen/")) return answer();
    if (!online) throw new TypeError("Failed to fetch");
    sent.push(JSON.parse(init!.body as string) as Body);
    return new Response(null, { status: 204 });
  });
  return sent;
}

async function pass(ms: number) {
  await act(async () => {
    await vi.advanceTimersByTimeAsync(ms);
  });
}

/** The rows of a kind as the server ends up with them: the last report of each id. */
function stored(sent: Body[], kind: string): Told[] {
  const byId = new Map<string, Told>();
  for (const row of sent.flatMap((body) => body.rows)) if (row.kind === kind) byId.set(row.id, row);
  return [...byId.values()];
}

/** A new page load of the same tab, for `email`. */
function reload(email: string) {
  stop?.();
  forgetForTests();
  stop = startRecording(email);
}

test("a picture's link in the chat is named by its alt, with where it leads", async () => {
  const sent = serve();
  const picture = {
    kind: "picture",
    url: "/media/sessions/s1/scene2.png",
    position: 1,
    scene: 2,
  } as Attachment;
  render(
    <section data-area="Chat">
      <AttachmentView attachment={picture} role="agent" label="Scene 2 picture" cover={undefined} />
    </section>,
  );
  stop = startRecording();
  fireEvent.click(screen.getByRole("img"));
  await pass(5000);

  expect(stored(sent, "click")).toEqual([
    expect.objectContaining({
      name: "Picture the agent made (1)",
      role: "link",
      to: "/media/sessions/s1/scene2.png",
      new_tab: true,
      area: "Chat",
      thing: "Scene 2 picture",
    }),
  ]);
});

test("a control is named by its icon, its label elsewhere, or where its link leads", async () => {
  const sent = serve();
  render(
    <>
      <button data-testid="icon">
        <svg>
          <title>Close</title>
        </svg>
      </button>
      <span id="words">Whole ad</span>
      <button data-testid="labelled" aria-labelledby="words">
        x
      </button>
      <a data-testid="bare" href="/terms">
        <img alt="" />
      </a>
    </>,
  );
  stop = startRecording();
  for (const id of ["icon", "labelled", "bare"]) {
    const control = screen.getByTestId(id);
    control.addEventListener("click", (event) => event.preventDefault());
    fireEvent.click(control);
  }
  await pass(5000);

  expect(stored(sent, "click").map((row) => row.name)).toEqual(["Close", "Whole ad", "terms"]);
});

test.each([
  ["https://shop.example/bags?ref=secret", "shop.example"],
  ["/start/abcdef", "/start/…"],
  ["/reset/mq/c8x-3f9a", "/reset/…/…"],
  ["/terms?from=secret", "/terms"],
  ["mailto:someone@example.com", "mailto"],
])("a link to %s says only %s", async (href, to) => {
  const sent = serve();
  render(<a href={href}>Go</a>);
  const link = screen.getByText("Go");
  link.addEventListener("click", (event) => event.preventDefault());
  stop = startRecording();
  fireEvent.click(link);
  await pass(5000);

  expect(stored(sent, "click")).toEqual([expect.objectContaining({ name: "Go", to })]);
  expect(JSON.stringify(sent)).not.toMatch(/secret|someone/);
});

test("a path keeps plain words, numbers and a chat's id", () => {
  const chat = "0b9c7a52-3c1e-4f7e-9d38-2f1a5c0b7e11";
  expect(cutPath(`/chats/${chat}`)).toBe(`/chats/${chat}`);
  expect(cutPath("/api/plan-cards/12/answer/?x=1")).toBe("/api/plan-cards/12/answer/");
  expect(cutPath("/api/shop-links/Xy_9-kd83hFJ2/open/")).toBe("/api/shop-links/…/open/");
});

test("a link opened with the middle button is a press that opens a new tab", async () => {
  const sent = serve();
  render(<a href="/terms">Terms</a>);
  stop = startRecording();
  fireEvent(
    screen.getByText("Terms"),
    new MouseEvent("auxclick", { button: 1, bubbles: true, cancelable: true }),
  );
  await pass(5000);
  expect(stored(sent, "click")).toEqual([expect.objectContaining({ to: "/terms", new_tab: true })]);
});

test("a press on a disabled button is told as off, and a scroll begun on one is none", async () => {
  const sent = serve();
  render(
    <button disabled>
      <span>Make 3 ads</span>
    </button>,
  );
  stop = startRecording();
  const inside = screen.getByText("Make 3 ads");
  fireEvent.pointerDown(inside);
  fireEvent.pointerUp(inside);
  fireEvent.pointerDown(inside);
  fireEvent.pointerUp(document.body);
  await pass(5000);
  expect(stored(sent, "click")).toEqual([
    expect.objectContaining({ name: "Make 3 ads", off: true }),
  ]);
});

test("a toggle and a checkbox say how they stand after the press", async () => {
  const sent = serve();
  render(
    <>
      <button
        aria-expanded={false}
        onClick={(event) => event.currentTarget.setAttribute("aria-expanded", "true")}
      >
        Earlier versions
      </button>
      <label>
        <input type="checkbox" />
        Keep sound
      </label>
    </>,
  );
  stop = startRecording();
  fireEvent.click(screen.getByText("Earlier versions"));
  fireEvent.click(screen.getByText("Keep sound"));
  await pass(5000);
  expect(stored(sent, "click")).toEqual([
    expect.objectContaining({ name: "Earlier versions", state: "opened" }),
    expect.objectContaining({ name: "Keep sound", role: "checkbox", state: "on" }),
  ]);
});

test("a choice picked from a list and Escape are told", async () => {
  const sent = serve();
  render(
    <select aria-label="Length" data-area="Chat">
      <option value="a">15 seconds</option>
      <option value="b">30 seconds</option>
    </select>,
  );
  stop = startRecording();
  fireEvent.change(screen.getByLabelText("Length"), { target: { value: "b" } });
  fireEvent.keyDown(document.body, { key: "Escape" });
  await pass(5000);
  expect(stored(sent, "picked")).toEqual([
    expect.objectContaining({ name: "Length", choice: "30 seconds", area: "Chat" }),
  ]);
  expect(stored(sent, "key")).toEqual([expect.objectContaining({ key: "Escape" })]);
});

const IDEAS = {
  id: 7,
  opening: "",
  buy: "",
  questions: [
    {
      key: "plan",
      asks: "Which idea?",
      choices: ["Hot all morning", "Fits the holder"].map((title) => ({
        kind: "Demo",
        seconds: 15,
        title,
        built_on: "",
        opens: "",
        why: "",
      })),
      pick: 0,
    },
    { key: "voice", asks: "Who speaks?", choices: ["A voice", "Nobody"], pick: 0 },
  ],
  state: "open",
} as unknown as PlanCard;

test("a press on the Ideas card says which idea or question it was on", async () => {
  const sent = serve();
  render(<PlanCardView card={IDEAS} state="open" answer={null} onAnswer={async () => {}} />);
  stop = startRecording();
  fireEvent.click(screen.getByRole("button", { name: "Fits the holder" }));
  fireEvent.click(screen.getByRole("button", { name: "Next question" }));
  await pass(5000);
  expect(stored(sent, "click")).toEqual([
    expect.objectContaining({ name: "Fits the holder", thing: "Idea 2 of 2", area: "Ideas card" }),
    expect.objectContaining({ name: "Next question", thing: "Question 1 of 2" }),
  ]);
});

test("nothing typed, copied or named by a file is ever in what is sent", async () => {
  const sent = serve();
  const secret = "zebrafish";
  const file = (name: string, type: string) => new File(["1234"], name, { type });
  render(
    <form data-area="Message box">
      <textarea aria-label="Message" />
      <input aria-label="Password" type="password" />
      <input aria-label="Photos" type="file" multiple />
      <p>Some words on the page {secret}</p>
      <Thumb photo={{ name: `${secret}.png`, url: "/x.png" }} onRemove={() => {}} />
    </form>,
  );
  stop = startRecording();
  const message = screen.getByLabelText<HTMLTextAreaElement>("Message");
  fireEvent.input(message, { target: { value: secret } });
  fireEvent.input(screen.getByLabelText("Password"), { target: { value: secret } });
  await pass(3000);
  fireEvent.paste(message, { clipboardData: { files: [] } });
  fireEvent.input(message, { target: { value: secret + secret } });
  fireEvent.click(message);
  message.setSelectionRange(0, 9);
  fireEvent.copy(message);
  fireEvent.blur(message);
  const files = [
    file(`${secret}.jpg`, "image/jpeg"),
    file(`${secret}.mp4`, "video/mp4"),
    file(`${secret}.HEIC`, ""),
  ];
  fireEvent.change(screen.getByLabelText("Photos"), { target: { files } });
  fireEvent.drop(message, { dataTransfer: { files: files.slice(0, 1) } });
  fireEvent.click(screen.getByAltText(`${secret}.png`));
  fireEvent.click(screen.getByLabelText(`Remove ${secret}.png`));
  await pass(20_000);

  expect(JSON.stringify(sent)).not.toContain(secret);
  expect(stored(sent, "typing")).toEqual([
    expect.objectContaining({ name: "Message", seconds: 3, chars: 18, pasted: true }),
    expect.objectContaining({ name: "Password", chars: null, pasted: false }),
  ]);
  expect(stored(sent, "copied")).toEqual([
    expect.objectContaining({ how: "copy", from: "box", chars: 9, area: "Message box" }),
  ]);
  expect(stored(sent, "files_picked")).toEqual([
    expect.objectContaining({
      name: "Photos",
      how: "picker",
      count: 3,
      pictures: 2,
      videos: 1,
      others: 0,
      bytes: 12,
    }),
    expect.objectContaining({ name: "Message", how: "drop", count: 1, bytes: 4 }),
  ]);
  expect(stored(sent, "click").map((row) => row.name)).toEqual([
    "Message",
    "A picked photo",
    "Remove a picked photo",
  ]);
});

/** A region with room to scroll, as jsdom lays nothing out. */
function region() {
  const chat = screen.getByTestId("chat");
  Object.defineProperty(chat, "scrollHeight", { configurable: true, value: 1000 });
  Object.defineProperty(chat, "clientHeight", { configurable: true, value: 400 });
  return (top: number) => {
    chat.scrollTop = top;
    fireEvent.scroll(chat);
  };
}

test("the person's scrolling is one row a stretch, and the chat's own is none", async () => {
  const sent = serve();
  render(<div data-testid="chat" data-area="Chat" />);
  const scrollTo = region();
  stop = startRecording();

  // The chat follows a new message, also right after Send was pressed.
  scrollTo(600);
  fireEvent.pointerDown(screen.getByTestId("chat").appendChild(document.createElement("button")));
  await pass(300);
  scrollTo(600);
  await pass(5000);
  expect(stored(sent, "scroll")).toEqual([]);

  for (const top of [500, 400, 300, 0]) {
    fireEvent.wheel(screen.getByTestId("chat"));
    scrollTo(top);
    await pass(500);
  }
  await pass(10_000);
  scrollTo(600);
  await pass(10_000);
  expect(stored(sent, "scroll")).toEqual([
    expect.objectContaining({ area: "Chat", seconds: 1.5, up: true, reached: "top" }),
  ]);
});

/** An IntersectionObserver the test drives. */
function fakeScreen() {
  let report: IntersectionObserverCallback;
  const watched = new Set<Element>();
  vi.stubGlobal(
    "IntersectionObserver",
    class {
      constructor(callback: IntersectionObserverCallback) {
        report = callback;
      }
      observe = (element: Element) => watched.add(element);
      unobserve = (element: Element) => watched.delete(element);
      disconnect = () => watched.clear();
    },
  );
  return (ratio: number) =>
    report(
      [...watched].map(
        (target) => ({ target, isIntersecting: ratio > 0, intersectionRatio: ratio }) as never,
      ),
      null as never,
    );
}

test("a marked box is seen once, after a second half on screen with the tab open", async () => {
  const sent = serve();
  const show = fakeScreen();
  showChat("chat-1");
  stop = startRecording();
  render(<PlanCardView card={IDEAS} state="open" answer={null} onAnswer={async () => {}} />);
  await pass(300);

  show(0.4);
  await pass(5000);
  show(0.6);
  await pass(500);
  show(0);
  await pass(5000);
  setVisibility("hidden");
  fireEvent(document, new Event("visibilitychange"));
  show(1);
  await pass(5000);
  expect(stored(sent, "seen")).toEqual([]);

  setVisibility("visible");
  fireEvent(document, new Event("visibilitychange"));
  await pass(5000);
  fireEvent.click(screen.getByRole("button", { name: "Next question" }));
  show(0);
  show(1);
  await pass(10_000);
  expect(stored(sent, "seen")).toEqual([
    expect.objectContaining({ name: "Ideas card", area: "Ideas card", session: "chat-1" }),
  ]);
});

test("a page load is told once with the first call, and a move to another page after", async () => {
  window.history.replaceState(null, "", "/chats/Xk3-secret?card=saved");
  vi.spyOn(document, "referrer", "get").mockReturnValue("https://mail.example.com/inbox/12");
  const sent = serve();
  stop = startRecording();
  await pass(0);
  expect(sent[0]).toMatchObject({ height: window.innerHeight, width: window.innerWidth });
  expect(sent[0].rows).toEqual([
    expect.objectContaining({
      kind: "page_loaded",
      how: "navigate",
      path: "/chats/…",
      keys: ["card"],
      from: "mail.example.com",
      zone: Intl.DateTimeFormat().resolvedOptions().timeZone,
      language: navigator.language,
      screen_w: window.screen.width,
      touch: false,
    }),
  ]);
  showChat("chat-1");
  showChat(null);
  // A second recording of the same page load tells no second load.
  stop();
  stop = startRecording();
  await pass(5000);
  expect(stored(sent, "page_loaded")).toHaveLength(1);

  showChat("chat-2");
  showChat(null);
  showChat(null);
  await pass(5000);
  expect(stored(sent, "page_shown")).toEqual([expect.objectContaining({ path: "/", keys: [] })]);
  expect(JSON.stringify(sent)).not.toMatch(/secret|saved|inbox/);
});

test("the same failing call is one row for a minute, then a new one", async () => {
  const sent = serve(() => Response.json({ detail: "Not found." }, { status: 404 }));
  stop = startRecording();
  for (let call = 0; call < 20; call += 1) {
    await apiFetch("/api/sessions/?after=" + call);
    await pass(2900);
  }
  await pass(5000);
  await apiFetch("/api/sessions/");
  await pass(5000);
  expect(stored(sent, "failed_call")).toEqual([
    expect.objectContaining({ path: "/api/sessions/", said: "Not found.", times: 20, seconds: 55 }),
    expect.objectContaining({ times: 1, seconds: 0 }),
  ]);
});

test("a call of 5 s or longer is slow, but not one that carried a file", async () => {
  const slowly = () =>
    new Promise<Response>((done) => setTimeout(() => done(Response.json({})), 6000));
  const sent = serve(slowly);
  stop = startRecording();
  void apiFetch("/api/sessions/?q=secret");
  void apiFetch("/api/sessions/", { method: "POST", body: new FormData() });
  await pass(12_000);
  expect(stored(sent, "slow_call")).toEqual([
    expect.objectContaining({ method: "GET", path: "/api/sessions/", ms: 6000, status: 200 }),
  ]);
});

test("the time a page was off screen makes no call slow", async () => {
  const slowly = () =>
    new Promise<Response>((done) => setTimeout(() => done(Response.json({})), 60_000));
  const turn = (state: DocumentVisibilityState) => {
    setVisibility(state);
    document.dispatchEvent(new Event("visibilitychange"));
  };
  const sent = serve(slowly);
  stop = startRecording();
  void apiFetch("/api/sessions/");
  await pass(2000);
  turn("hidden");
  await pass(56_000);
  turn("visible");
  await pass(4000);
  expect(stored(sent, "slow_call")).toEqual([]);

  void apiFetch("/api/sessions/");
  await pass(6000);
  turn("hidden");
  await pass(60_000);
  turn("visible");
  await pass(2000);
  expect(stored(sent, "slow_call")).toEqual([expect.objectContaining({ ms: 6000 })]);

  // Opened in a tab behind the others.
  stop();
  turn("hidden");
  const behind = serve(slowly);
  stop = startRecording();
  void apiFetch("/api/sessions/");
  await pass(57_000);
  turn("visible");
  await pass(5000);
  expect(stored(behind, "slow_call")).toEqual([]);
});

test("an uncaught error is told once and counted, cut, with no address in it", async () => {
  const sent = serve();
  stop = startRecording();
  const message = `No ${window.location.origin}/start/tok3n here ${"x".repeat(300)}`;
  const filename = "https://adforge.test/assets/index-Ab1.js";
  for (let time = 0; time < 3; time += 1) {
    window.dispatchEvent(new ErrorEvent("error", { message, filename, lineno: 12 }));
    await pass(4000);
  }
  const refused = Object.assign(new Event("unhandledrejection"), { reason: new Error("Nope") });
  window.dispatchEvent(refused);
  await pass(5000);
  const [error, promise] = stored(sent, "app_error");
  expect(error).toMatchObject({ how: "error", times: 3, where: "index-Ab1.js:12" });
  expect(error.message).toHaveLength(200);
  expect(error.message).not.toContain("tok3n");
  expect(promise).toMatchObject({ message: "Error: Nope", how: "promise", times: 1 });
});

test("a lost connection is told with how long it lasted", async () => {
  const sent = serve();
  stop = startRecording();
  await pass(0);
  online = false;
  window.dispatchEvent(new Event("offline"));
  await pass(40_000);
  online = true;
  window.dispatchEvent(new Event("online"));
  await pass(60_000);
  const rows = stored(sent, "offline");
  expect(rows).toEqual([expect.objectContaining({ seconds: 40 })]);
});

test("rows that could not be sent go with the same account's next page load", async () => {
  const sent = serve();
  render(<button>Pause</button>);
  stop = startRecording("shop@example.com");
  await pass(0);
  const firstPage = sent[0].page;
  online = false;
  fireEvent.click(screen.getByText("Pause"));
  await pass(1000);
  fireEvent(window, new Event("pagehide"));
  await pass(1000);
  expect(JSON.stringify(window.localStorage)).not.toContain("shop@example.com");

  await pass(8000);
  online = true;
  reload("shop@example.com");
  await pass(5000);
  const [press] = stored(sent, "click");
  expect(press).toMatchObject({ name: "Pause", page: firstPage, ago_ms: 10_000 });
  expect(sent.at(-1)!.page).not.toBe(firstPage);

  const calls = sent.length;
  reload("shop@example.com");
  await pass(5000);
  expect(sent.slice(calls).flatMap((body) => body.rows.map((row) => row.kind))).toEqual([
    "page_loaded",
  ]);
});

test("a row that grows after the chat changed stays with the chat it began in", async () => {
  const sent = serve();
  render(<textarea aria-label="Message" />);
  showChat("chat-1");
  stop = startRecording();
  fireEvent.input(screen.getByLabelText("Message"), { target: { value: "a" } });
  await pass(6000);
  showChat("chat-2");
  await pass(10_000);
  const told = sent.flatMap((body) => body.rows).filter((row) => row.kind === "typing");
  expect(told.map((row) => row.session)).toEqual(["chat-1", "chat-1"]);
});

test("another account's rows, and rows older than a day, are dropped", async () => {
  const sent = serve();
  render(<button>Pause</button>);
  const leaveOneBehind = async (email: string) => {
    online = false;
    reload(email);
    fireEvent.click(screen.getByText("Pause"));
    fireEvent(window, new Event("pagehide"));
    await pass(100);
    online = true;
  };
  await leaveOneBehind("one@example.com");
  reload("two@example.com");
  await pass(5000);
  reload("one@example.com");
  await pass(5000);
  await leaveOneBehind("one@example.com");
  stop?.();
  vi.setSystemTime(Date.now() + 25 * 60 * 60_000);
  reload("one@example.com");
  await pass(5000);
  expect(stored(sent, "click")).toEqual([]);
});

const activeSeconds = (sent: Body[]) =>
  sent.reduce((all, body) => all + (body.active_ms as number), 0) / 1000;

test("time doing something counts a moving pointer and a playing video, not a still page", async () => {
  const sent = serve();
  render(<video aria-label="Ad" />);
  stop = startRecording();
  await pass(30_000);
  expect(activeSeconds(sent)).toBe(0);
  for (let second = 0; second < 30; second += 1) {
    fireEvent.pointerMove(document.body, { screenX: second });
    await pass(1000);
  }
  await pass(30_000);
  expect(activeSeconds(sent)).toBeGreaterThanOrEqual(25);
  expect(activeSeconds(sent)).toBeLessThanOrEqual(35);

  const before = activeSeconds(sent);
  const paused = vi.spyOn(screen.getByLabelText<HTMLVideoElement>("Ad"), "paused", "get");
  paused.mockReturnValue(false);
  await pass(60_000);
  expect(activeSeconds(sent) - before).toBeGreaterThanOrEqual(50);
});

test("a page closed says so, and one back from the browser's store carries on", async () => {
  const sent = serve();
  render(<button>Pause</button>);
  stop = startRecording();
  await pass(0);
  fireEvent(window, new Event("pagehide"));
  setVisibility("hidden");
  fireEvent(document, new Event("visibilitychange"));
  await pass(0);
  expect(sent.slice(1)).toEqual([expect.objectContaining({ visible: false, left: "closed" })]);

  setVisibility("visible");
  fireEvent(window, Object.assign(new Event("pageshow"), { persisted: true }));
  fireEvent.click(screen.getByText("Pause"));
  await pass(5000);
  expect(sent[2]).toMatchObject({ visible: true });
  expect(stored(sent, "click")).toHaveLength(1);
});

test("a listener that breaks leaves the app and the other groups working", async () => {
  const sent = serve();
  vi.stubGlobal(
    "IntersectionObserver",
    class {
      constructor() {
        throw new Error("broken");
      }
    },
  );
  const pressed = vi.fn();
  render(<button onClick={pressed}>Pause</button>);
  stop = startRecording();
  vi.spyOn(Element.prototype, "closest").mockImplementationOnce(() => {
    throw new Error("broken");
  });
  fireEvent.click(screen.getByText("Pause"));
  fireEvent.click(screen.getByText("Pause"));
  await pass(5000);
  expect(pressed).toHaveBeenCalledTimes(2);
  expect(stored(sent, "click").length).toBeGreaterThanOrEqual(1);
});
