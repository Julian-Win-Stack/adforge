import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import type { SharedQuestion } from "./api";
import { forgetForTests } from "./pageSeen";
import { WatchPage } from "./WatchPage";

// Ticket #2015: on a link staff made for a shop, the shared video's page asks one question once
// the video is paused or over, and keeps the answer at the tap.

const UNANSWERED: SharedQuestion = {
  answer: null,
  text_sent: false,
  shop_link: null,
  link_in_email: false,
  seen_before: false,
};
let posts: Record<string, unknown>[] = [];
let refuse = false;
/** The kinds of the rows the page reported. */
let seen: string[] = [];

beforeEach(() => {
  posts = [];
  seen = [];
  forgetForTests();
  refuse = false;
  window.localStorage.clear();
  vi.useFakeTimers({ shouldAdvanceTime: true });
});

afterEach(() => {
  cleanup();
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

/** The page opened, its video loaded whole, with the server keeping the answers. */
async function open(question?: SharedQuestion) {
  let kept = question;
  vi.stubGlobal("fetch", async (url: string, init?: RequestInit) => {
    if (url.startsWith("/api/shared/code/?"))
      return Response.json({ video: "/shared/code/video.mp4", question: kept });
    if (url === "/api/shared/code/answer/") {
      if (refuse) return new Response(null, { status: 500 });
      const said = JSON.parse(String(init?.body)) as Record<string, string>;
      posts.push(said);
      kept = { ...kept!, answer: said.answer as "yes", text_sent: "text" in said };
      return Response.json(kept);
    }
    if (url === "/api/shared/code/seen/")
      seen.push(
        ...(JSON.parse(String(init?.body)) as { rows: { kind: string }[] }).rows.map(
          (row) => row.kind,
        ),
      );
    return new Response(null, { status: 204 });
  });
  render(<WatchPage code="code" />);
  const video = (await screen.findByLabelText("Shared video")) as HTMLVideoElement;
  await waitFor(() => expect(video.getAttribute("src")).toBeTruthy());
  let paused = true;
  Object.defineProperties(video, {
    duration: { get: () => 10 },
    buffered: { get: () => ({ length: 1, start: () => 0, end: () => 10 }) },
    paused: { get: () => paused },
    currentTime: { value: 0, writable: true },
  });
  video.play = () => {
    paused = false;
    video.dispatchEvent(new Event("play"));
    return Promise.resolve();
  };
  const fire = (name: string) => act(() => void video.dispatchEvent(new Event(name)));
  const wait = (ms = 500) => act(() => vi.advanceTimersByTime(ms));
  return {
    video,
    fire,
    wait,
    play: () => act(() => void video.play()),
    pause() {
      paused = true;
      fire("pause");
    },
    end() {
      video.currentTime = 10;
      paused = true;
      fire("pause");
      fire("ended");
      wait();
    },
  };
}

const heading = () => screen.queryByRole("heading")?.textContent ?? null;
const ASKED = "Julian here. I made this for you. Is it good enough to post?";

test("the question shows when the video ends, and Watch again plays it from the start", async () => {
  const page = await open(UNANSWERED);
  expect(heading()).toBeNull();
  page.play();
  expect(heading()).toBeNull();

  page.end();
  expect(heading()).toBe(ASKED);
  expect(page.video.controls).toBe(false);

  fireEvent.click(screen.getByRole("button", { name: "Watch again" }));
  expect(page.video.currentTime).toBe(0);
  expect(heading()).toBeNull();
  expect(page.video.controls).toBe(true);
  expect(screen.queryByRole("button", { name: "Watch again" })).toBeNull();
});

test.each([
  ["an iPhone's own full screen closes at the end, so the question is there", UNANSWERED, 1, false],
  ["it stays open on a link with no question", undefined, 0, false],
  ["a laptop's or Android's full screen is left alone", UNANSWERED, 0, true],
])("%s", async (_name, question, closed, standard) => {
  const page = await open(question);
  const leave = vi.fn();
  Object.assign(page.video, { webkitDisplayingFullscreen: true, webkitExitFullscreen: leave });
  if (standard)
    Object.defineProperty(document, "fullscreenElement", { value: page.video, configurable: true });
  page.play();
  page.pause();
  page.wait();
  expect(leave).not.toHaveBeenCalled();
  page.play();
  page.end();
  expect(leave).toHaveBeenCalledTimes(closed);
  Reflect.deleteProperty(document, "fullscreenElement");
});

test("the question half on screen is reported once, not under an iPhone's full screen", async () => {
  const watched = new Set<() => void>();
  let ratio = 0.5;
  vi.stubGlobal(
    "IntersectionObserver",
    class {
      show: () => void;
      constructor(tell: (entries: unknown[]) => void) {
        this.show = () => tell([{ isIntersecting: true, intersectionRatio: ratio }]);
      }
      observe() {
        watched.add(this.show);
      }
      disconnect() {
        watched.delete(this.show);
      }
    },
  );
  const onScreen = () => act(() => watched.forEach((show) => show()));
  const page = await open(UNANSWERED);
  const reported = () => seen.filter((kind) => kind === "question_seen").length;
  onScreen();
  page.play();
  page.fire("webkitbeginfullscreen");
  page.pause();
  page.wait();
  onScreen();
  page.wait(6000);
  expect(reported()).toBe(0);

  page.fire("webkitendfullscreen");
  ratio = 0.4;
  onScreen();
  page.wait(6000);
  expect(reported()).toBe(0);
  ratio = 0.5;
  onScreen();
  onScreen();
  page.wait(6000);
  await waitFor(() => expect(reported()).toBe(1));
});

test("an answer from an earlier visit is not a question seen", async () => {
  const observed = vi.fn();
  vi.stubGlobal(
    "IntersectionObserver",
    class {
      observe = observed;
      disconnect() {}
    },
  );
  await open({ ...UNANSWERED, answer: "yes", seen_before: true });
  expect(heading()).not.toBeNull();
  expect(observed).not.toHaveBeenCalled();
});

test("a pause shows the question, and a press on the picture carries on from there", async () => {
  const page = await open(UNANSWERED);
  page.play();
  page.video.currentTime = 4;
  page.pause();
  page.wait();
  expect(heading()).toBe(ASKED);

  fireEvent.click(page.video);
  expect(page.video.currentTime).toBe(4);
  expect(heading()).toBeNull();
});

test("dragging the video's time bar never brings the question up", async () => {
  // As Chrome tells it: the bar takes the pointer, and no press is reported.
  const page = await open(UNANSWERED);
  page.play();
  fireEvent.gotPointerCapture(page.video);
  page.pause();
  page.wait(2000);
  expect(heading()).toBeNull();
  fireEvent.lostPointerCapture(page.video);
  page.play();
  page.wait(2000);
  expect(heading()).toBeNull();
});

test("a second press on the spot that paused the video plays on, whatever is there now", async () => {
  const page = await open(UNANSWERED);
  page.play();
  fireEvent.pointerMove(page.video, { clientX: 300, clientY: 500 });
  page.pause();
  page.wait();
  const choice = screen.getByRole("button", { name: "Yes, I'd post it" });
  fireEvent.click(choice, { detail: 1, clientX: 302, clientY: 501 });
  expect(posts).toEqual([]);
  expect(heading()).toBeNull();

  // Elsewhere, or once they had time to read, it is an answer.
  page.pause();
  page.wait();
  page.wait(3500);
  fireEvent.click(choice, { detail: 1, clientX: 302, clientY: 501 });
  expect(await screen.findByText("It's yours. Post it anywhere.")).toBeTruthy();
});

test("Space plays on from a pause", async () => {
  const page = await open(UNANSWERED);
  page.play();
  fireEvent.keyDown(page.video, { key: " " });
  page.pause();
  page.wait();
  expect(document.activeElement).toBe(page.video);
  fireEvent.keyDown(page.video, { key: " " });
  expect(heading()).toBeNull();
});

test("one tap keeps a Not yet, and the words go on Send", async () => {
  const page = await open(UNANSWERED);
  page.play();
  page.end();

  fireEvent.click(screen.getByRole("button", { name: "Not yet, the product looks wrong" }));
  const box = (await screen.findByLabelText("What should change? (optional)")) as HTMLElement;
  expect(posts).toMatchObject([{ answer: "product_wrong", viewer: expect.any(String) }]);
  expect(posts[0]).not.toHaveProperty("text");
  expect(screen.queryByRole("button", { name: "Yes, I'd post it" })).toBeNull();
  expect(screen.queryByRole("link", { name: "Fix it free in AdForge" })).toBeNull();
  expect((screen.getByRole("button", { name: "Send" }) as HTMLButtonElement).disabled).toBe(true);

  // Words not sent yet stay while they watch again.
  fireEvent.change(box, { target: { value: "The clasp is too big." } });
  fireEvent.click(screen.getByRole("button", { name: "Watch again" }));
  page.end();
  fireEvent.click(screen.getByRole("button", { name: "Send" }));

  expect(await screen.findByText("Sent. Thank you!")).toBeTruthy();
  expect(posts[1]).toMatchObject({ answer: "product_wrong", text: "The clasp is too big." });
});

test("a tap that couldn't be saved says so and can be tapped again", async () => {
  const page = await open(UNANSWERED);
  page.play();
  page.end();
  refuse = true;
  fireEvent.click(screen.getByRole("button", { name: "Yes, I'd post it" }));
  expect((await screen.findByRole("alert")).textContent).toBe(
    "Couldn't save that. Please try again.",
  );

  refuse = false;
  fireEvent.click(screen.getByRole("button", { name: "Yes, I'd post it" }));
  expect(await screen.findByText("It's yours. Post it anywhere.")).toBeTruthy();
});

test.each([
  ["yes", "It's yours. Post it anywhere.", "Make another ad free"],
  ["not_my_style", ASKED, "Fix it free in AdForge"],
  ["no_video_ads", ASKED, null],
] as const)("after %s, a later visit shows the state after it", async (answer, says, button) => {
  await open({
    answer,
    text_sent: false,
    shop_link: "/start/abc",
    link_in_email: false,
    seen_before: true,
  });

  expect(heading()).toBe(says);
  expect(screen.getByText(/^You said: /)).toBeTruthy();
  expect(screen.queryByRole("button", { name: "Yes, I'd post it" })).toBeNull();
  const links = screen.getAllByRole("link").filter((link) => !link.hasAttribute("download"));
  expect(links.map((link) => [link.textContent, link.getAttribute("href")])).toEqual(
    button ? [[button, "/start/abc"]] : [],
  );
  expect(screen.queryByLabelText("What do you use for ads today?") !== null).toBe(
    answer === "no_video_ads",
  );
});

test("someone who watched before is asked at once, beside the round play button", async () => {
  const page = await open({ ...UNANSWERED, seen_before: true });

  expect(heading()).toBe(ASKED);
  page.wait(1000);
  expect(screen.getByRole("button", { name: "Play video" })).toBeTruthy();
  expect(screen.queryByRole("button", { name: "Watch again" })).toBeNull();
  page.play();
  expect(heading()).toBeNull();
});

test("Change brings the four answers back: the same one keeps it, another replaces it", async () => {
  await open({ ...UNANSWERED, answer: "product_wrong", text_sent: true, seen_before: true });
  expect(screen.getByText("Sent. Thank you!")).toBeTruthy();

  fireEvent.click(screen.getByRole("button", { name: "Change" }));
  const same = screen.getByRole("button", { name: "Not yet, the product looks wrong" });
  expect(same.getAttribute("aria-pressed")).toBe("true");
  fireEvent.click(same);
  expect(screen.getByText("You said: Not yet, the product looks wrong")).toBeTruthy();
  expect(posts).toEqual([]);

  fireEvent.click(screen.getByRole("button", { name: "Change" }));
  fireEvent.click(screen.getByRole("button", { name: "Not yet, it's not my style" }));
  expect(await screen.findByText("You said: Not yet, it's not my style")).toBeTruthy();
  expect(posts).toMatchObject([{ answer: "not_my_style" }]);
  expect(screen.getByLabelText("What should change? (optional)")).toBeTruthy();
});

test("a link with no question stays as it was when paused or over", async () => {
  const page = await open();
  page.play();
  page.end();

  expect(heading()).toBeNull();
  expect(screen.queryByRole("button", { name: "Watch again" })).toBeNull();
  expect(page.video.controls).toBe(true);
});

// Once a shop has started, its link signs in anyone who opens it, and videos get forwarded.
test.each([
  ["yes", "To make another ad free, open your own link in Julian's email."],
  ["product_wrong", "To fix it free, open your own link in Julian's email."],
  ["no_video_ads", null],
] as const)("after %s, a viewer not given the link is told where it is", async (answer, line) => {
  await open({
    answer,
    text_sent: false,
    shop_link: null,
    link_in_email: true,
    seen_before: true,
  });

  expect(screen.queryByText(/^To .*open your own link in Julian's email\.$/)?.textContent).toBe(
    line ?? undefined,
  );
  expect(screen.queryByRole("link", { name: /free/ })).toBeNull();
});
