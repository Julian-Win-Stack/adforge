import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import type { SharedAnswerPick, SharedDownload, SharedQuestion, ShopOffer } from "./api";
import { forgetForTests } from "./pageSeen";
import { WatchPage } from "./WatchPage";

// Ticket #2015: on a link staff made for a shop, the shared video's page asks one question once
// the video is paused or over, and keeps the answer at the tap.

const UNANSWERED: SharedQuestion = {
  answer: null,
  text_sent: false,
  own_words: "",
  shop_link: null,
  link_in_email: false,
  seen_before: false,
};
let posts: Record<string, unknown>[] = [];
let refuse = false;
/** The kinds of the rows the page reported. */
let seen: string[] = [];
/** The feedback box's steps it reported. */
let steps: Record<string, unknown>[] = [];

beforeEach(() => {
  posts = [];
  seen = [];
  steps = [];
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
async function open(question?: SharedQuestion, download: SharedDownload = { state: "open" }) {
  let kept = question;
  vi.stubGlobal("fetch", async (url: string, init?: RequestInit) => {
    if (url.startsWith("/api/shared/code/?"))
      return Response.json({
        video: "/shared/code/video.mp4",
        question: kept,
        download,
      });
    if (url === "/api/shared/code/answer/") {
      if (refuse) return new Response(null, { status: 500 });
      const said = JSON.parse(String(init?.body)) as Record<string, string> & {
        answer: SharedAnswerPick | null;
      };
      posts.push(said);
      kept = {
        ...kept!,
        answer: said.answer,
        text_sent: Boolean(said.text),
        own_words: said.text ?? "",
      };
      return Response.json(kept);
    }
    if (url === "/api/shared/code/seen/") {
      const { rows } = JSON.parse(String(init?.body)) as { rows: { kind: string }[] };
      seen.push(...rows.map((row) => row.kind));
      steps.push(...rows.filter((row) => row.kind === "box_step"));
    }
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
    /** Paused after playing to `at` of its 10 seconds. */
    pause(at = 8) {
      video.currentTime = at;
      fire("timeupdate");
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
const ASKED = "Is it good enough to post?";
const SENT = "✓ Sent to Julian. Thank you!";
/** The quiet lines above and under the question, as shown. */
const around = () =>
  [...document.querySelectorAll(".question-line")].map((line) => line.textContent);
const FIRST = [
  "Julian here. I built this alone and made this for you.",
  "Be as harsh as you like. I truly want to understand you guys.",
];
const AGAIN = [
  "Julian here again. Your answer would mean a lot to me.",
  "One tap is enough, even a harsh one.",
];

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
  // The question stays from here on, with the words for a second watch.
  expect(heading()).toBe(ASKED);
  expect(around()).toEqual(FIRST);
  expect(page.video.controls).toBe(true);
  expect(screen.queryByRole("button", { name: "Watch again" })).toBeNull();
});

/** What the page moved into view, and how. */
let moves: { to: Element; how: unknown }[] = [];
beforeEach(() => {
  moves = [];
  Element.prototype.scrollIntoView = function (how) {
    moves.push({ to: this, how });
  };
});
afterEach(() => {
  Reflect.deleteProperty(Element.prototype, "scrollIntoView");
});
const ownWordsRow = () => screen.getByLabelText("Or tell me in your own words");

test("each time it asks, the page makes room and moves to the whole question", async () => {
  const page = await open(UNANSWERED);
  const asking = () => screen.getByRole("main").getAttribute("data-asking");
  page.play();
  page.wait(1000);
  expect(asking()).toBeNull();

  page.end();
  expect(asking()).toBe("true");
  page.wait();
  expect(moves).toHaveLength(1);
  expect(moves[0].to.contains(ownWordsRow())).toBe(true);
  // Only as far as it takes: nothing moves where all of it already shows.
  expect(moves[0].how).toMatchObject({ block: "nearest" });

  page.play();
  page.wait(1000);
  expect(asking()).toBe("true");
  expect(moves).toHaveLength(1);
  page.end();
  page.wait();
  expect(moves).toHaveLength(2);
});

test("the page waits for the video to step back, and stays when it plays on before that", async () => {
  const page = await open(UNANSWERED);
  page.play();
  page.pause();
  page.wait(400);
  expect(heading()).toBe(ASKED);
  page.wait(260);
  expect(moves).toEqual([]);
  page.play();
  page.wait(1000);
  expect(moves).toEqual([]);
});

test("asked on opening, the page moves again once the video has its size, but not under a writer", async () => {
  const page = await open({ ...UNANSWERED, seen_before: true });
  page.wait();
  expect(moves).toHaveLength(1);
  page.fire("loadedmetadata");
  page.wait();
  expect(moves).toHaveLength(2);

  act(() => ownWordsRow().focus());
  page.fire("loadedmetadata");
  page.wait();
  expect(moves).toHaveLength(2);
});

test("the page stays at an open offer box when the question comes", async () => {
  const box: ShopOffer = {
    kind: "card",
    founder_note: "",
    video: null,
    lines: ["Add a card to download this ad"],
    note: "",
    button: "Add your card",
    button_note: "",
    small_print: "",
    terms_url: "/terms",
  };
  const page = await open(UNANSWERED, { state: "ask", box, shop_link: null });
  page.play();
  fireEvent.click(screen.getByRole("button", { name: "Download" }));
  expect(screen.getByRole("button", { name: "Add your card" })).toBeTruthy();
  expect(giveFeedback()).toBeTruthy();
  page.end();
  page.wait();
  expect(screen.getByRole("heading", { name: ASKED })).toBeTruthy();
  expect(moves).toEqual([]);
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
  page.pause();
  page.wait();
  expect(heading()).toBe(ASKED);

  fireEvent.click(page.video);
  expect(page.video.currentTime).toBe(8);
  expect(page.video.controls).toBe(true);
  expect(heading()).toBe(ASKED);
});

test("a pause before three quarters leaves the video as it is, a later one asks", async () => {
  const page = await open(UNANSWERED);
  page.play();
  page.pause(7.4);
  page.wait(2000);
  expect(heading()).toBeNull();
  expect(page.video.controls).toBe(true);
  expect(screen.queryByRole("button", { name: /watch/i })).toBeNull();

  // Looking for a place while paused is not a pause there.
  page.video.currentTime = 9;
  page.fire("seeked");
  page.wait();
  expect(heading()).toBeNull();
  Object.defineProperty(page.video, "ended", { value: true, configurable: true });
  page.video.currentTime = 10;
  page.fire("seeked");
  page.wait();
  expect(heading()).toBeNull();
  Reflect.deleteProperty(page.video, "ended");

  page.play();
  page.pause(7.6);
  page.wait();
  expect(heading()).toBe(ASKED);

  // On every watch: an early pause does nothing the second time either.
  page.wait();
  page.play();
  page.pause(3);
  page.wait();
  expect(page.video.controls).toBe(true);
  expect(screen.queryByRole("button", { name: /watch/i })).toBeNull();
  page.play();
  page.pause(7.6);
  page.wait();
  expect(around()).toEqual(AGAIN);
});

test("after a pause the button is Keep watching, and it carries on from there", async () => {
  const page = await open(UNANSWERED);
  page.play();
  page.pause();
  page.wait();
  expect(screen.queryByRole("button", { name: "Watch again" })).toBeNull();

  fireEvent.click(screen.getByRole("button", { name: "Keep watching" }));
  expect(page.video.currentTime).toBe(8);
  expect(heading()).toBe(ASKED);
  expect(page.video.controls).toBe(true);

  page.end();
  expect(screen.queryByRole("button", { name: "Keep watching" })).toBeNull();
  expect(screen.getByRole("button", { name: "Watch again" })).toBeTruthy();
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
  expect(page.video.controls).toBe(true);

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
  expect(page.video.controls).toBe(true);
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
  // The tap is saved, and nothing on the page looks unsent.
  expect(screen.getByText(SENT)).toBeTruthy();
  expect(send()).toBeNull();
  fireEvent.focus(box);
  expect(send().disabled).toBe(true);

  // Words not sent yet stay while they watch again.
  fireEvent.change(box, { target: { value: "The clasp is too big." } });
  fireEvent.click(screen.getByRole("button", { name: "Watch again" }));
  page.end();
  fireEvent.click(screen.getByRole("button", { name: "Send" }));

  expect(await screen.findByText("“The clasp is too big.”")).toBeTruthy();
  expect(screen.getAllByText(/Sent/)).toHaveLength(1);
  expect(posts[1]).toMatchObject({
    answer: "product_wrong",
    text: "The clasp is too big.",
    box: "follow_up",
  });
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
    ...UNANSWERED,
    answer,
    shop_link: "/start/abc",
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
  expect(heading()).toBe(ASKED);
  page.pause(2);
  page.wait(1000);
  expect(heading()).toBe(ASKED);
  expect(screen.queryByRole("button", { name: /watch/i })).toBeNull();
});

test("a video that stops to load and plays on is not watched again", async () => {
  const page = await open(UNANSWERED);
  page.play();
  page.pause();
  // The page asks for an instant only, as when the video itself plays on after a stop.
  page.wait(410);
  page.play();
  page.end();
  expect(around()).toEqual(FIRST);
});

test("after the end, moved back without playing, the button is Keep watching", async () => {
  const page = await open(UNANSWERED);
  page.play();
  page.end();
  expect(screen.getByRole("button", { name: "Watch again" })).toBeTruthy();

  Object.defineProperty(page.video, "ended", { value: false });
  page.video.currentTime = 8;
  page.fire("seeked");
  expect(screen.getByRole("button", { name: "Keep watching" })).toBeTruthy();
});

test("Change brings the four answers back, and another replaces the first", async () => {
  await open({ ...UNANSWERED, answer: "product_wrong", text_sent: true, seen_before: true });
  expect(screen.getByText(SENT)).toBeTruthy();

  fireEvent.click(screen.getByRole("button", { name: "Change" }));
  const lit = screen.getByRole("button", { name: "Not yet, the product looks wrong" });
  expect(lit.getAttribute("aria-pressed")).toBe("true");
  fireEvent.click(screen.getByRole("button", { name: "Not yet, it's not my style" }));
  expect(await screen.findByText("You said: Not yet, it's not my style")).toBeTruthy();
  expect(posts).toMatchObject([{ answer: "not_my_style" }]);
  expect(screen.getByLabelText("What should change? (optional)")).toBeTruthy();
});

test("a press on the lit answer takes it off, and words then go alone", async () => {
  await open({ ...UNANSWERED, answer: "not_my_style", seen_before: true });
  fireEvent.click(screen.getByRole("button", { name: "Change" }));
  const lit = screen.getByRole("button", { name: "Not yet, it's not my style" });
  fireEvent.click(lit);

  await waitFor(() => expect(lit.getAttribute("aria-pressed")).toBe("false"));
  expect(posts).toMatchObject([{ answer: null }]);
  expect(posts[0]).not.toHaveProperty("text");
  // They are someone who hasn't answered, with the list still open.
  expect(around()).toEqual(AGAIN);
  expect(screen.queryByText(SENT)).toBeNull();

  fireEvent.change(ownWords(), { target: { value: "Too fast" } });
  fireEvent.click(send());
  expect(await screen.findByText("You said: “Too fast”")).toBeTruthy();
  expect(posts[1]).toMatchObject({ answer: "own_words", text: "Too fast", box: "own_words" });
});

test("taken off with words in the row, the words are the answer and the list stays", async () => {
  await open({ ...UNANSWERED, answer: "yes", seen_before: true });
  fireEvent.click(screen.getByRole("button", { name: "Change" }));
  fireEvent.change(ownWords(), { target: { value: "Too fast" } });
  act(() => ownWords().focus());
  const lit = screen.getByRole("button", { name: "Yes, I'd post it" });
  fireEvent.click(lit);

  await waitFor(() => expect(lit.getAttribute("aria-pressed")).toBe("false"));
  expect(posts).toMatchObject([{ answer: "own_words", text: "Too fast" }]);
  expect(ownWords().value).toBe("Too fast");
  expect(document.activeElement).toBe(ownWords());
  // The same words sent again are nothing new.
  fireEvent.click(send());
  expect(screen.getByText("You said: “Too fast”")).toBeTruthy();
  expect(posts).toHaveLength(1);
});

test("Send while an answer is lit sends the words with it", async () => {
  await open({ ...UNANSWERED, answer: "yes", seen_before: true });
  fireEvent.click(screen.getByRole("button", { name: "Change" }));
  fireEvent.change(ownWords(), { target: { value: "Love the music" } });
  fireEvent.click(send());

  expect(await screen.findByText("“Love the music”")).toBeTruthy();
  expect(screen.getByText("You said: Yes, I'd post it")).toBeTruthy();
  expect(posts).toMatchObject([{ answer: "yes", text: "Love the music" }]);
});

const ownWords = () =>
  screen.queryByRole("textbox", { name: "Or tell me in your own words" }) as HTMLTextAreaElement;
const send = () => screen.queryByRole("button", { name: "Send" }) as HTMLButtonElement;

test("words go with no tap, show back, and Change brings them back to edit", async () => {
  const page = await open({ ...UNANSWERED, shop_link: "/start/abc" });
  page.play();
  page.end();
  expect(ownWords().placeholder).toBe("Or tell me in your own words…");
  expect(send()).toBeNull();

  fireEvent.focus(ownWords());
  expect(send().disabled).toBe(true);
  fireEvent.change(ownWords(), { target: { value: " \n" } });
  expect(send().disabled).toBe(true);
  expect(screen.getByRole("button", { name: "Yes, I'd post it" })).toBeTruthy();
  fireEvent.change(ownWords(), { target: { value: "The music is too loud" } });
  fireEvent.click(send());

  expect(await screen.findByText("You said: “The music is too loud”")).toBeTruthy();
  expect(posts).toMatchObject([{ answer: "own_words", text: "The music is too loud" }]);
  expect(screen.getByText(SENT)).toBeTruthy();
  expect(screen.queryByRole("textbox")).toBeNull();
  expect(screen.getByRole("link", { name: "Change it free in AdForge" })).toBeTruthy();

  // The same words again are no new answer.
  fireEvent.click(screen.getByRole("button", { name: "Change" }));
  expect(ownWords().value).toBe("The music is too loud");
  fireEvent.click(send());
  expect(screen.getByText(SENT)).toBeTruthy();
  expect(posts).toHaveLength(1);

  fireEvent.click(screen.getByRole("button", { name: "Change" }));
  fireEvent.change(ownWords(), { target: { value: "Too dark" } });
  fireEvent.click(send());
  expect(await screen.findByText("You said: “Too dark”")).toBeTruthy();
  expect(posts[1]).toMatchObject({ answer: "own_words", text: "Too dark" });
});

test("words sent with a pick are taken back by erasing them, and the pick stays", async () => {
  await open({
    ...UNANSWERED,
    answer: "product_wrong",
    text_sent: true,
    own_words: "Too big",
    seen_before: true,
  });
  fireEvent.click(screen.getByRole("button", { name: "Change" }));
  act(() => ownWords().focus());
  fireEvent.change(ownWords(), { target: { value: " " } });
  expect(send().disabled).toBe(false);
  fireEvent.click(send());

  // A pick with no words: it is sent, and the box after it asks again.
  expect(await screen.findByLabelText("What should change? (optional)")).toBeTruthy();
  expect(posts).toMatchObject([{ answer: "product_wrong", text: "", box: "own_words" }]);
  expect(screen.getByText("You said: Not yet, the product looks wrong")).toBeTruthy();
  expect(screen.getByText(SENT)).toBeTruthy();
  expect(screen.queryByText("“Too big”")).toBeNull();

  // Nothing is left to take back.
  fireEvent.click(screen.getByRole("button", { name: "Change" }));
  fireEvent.focus(ownWords());
  expect(send().disabled).toBe(true);
});

test("words with no pick are taken back by erasing them, and no answer is left", async () => {
  await open({
    ...UNANSWERED,
    answer: "own_words",
    text_sent: true,
    own_words: "Too loud",
    seen_before: true,
  });
  fireEvent.click(screen.getByRole("button", { name: "Change" }));
  act(() => ownWords().focus());
  fireEvent.change(ownWords(), { target: { value: " " } });
  expect(send().disabled).toBe(false);
  act(() => send().focus());
  fireEvent.click(send());

  await waitFor(() => expect(screen.queryByText(SENT)).toBeNull());
  expect(posts).toMatchObject([{ answer: null }]);
  // The question as before an answer, its row closed, and the keyboard's place still in it.
  await waitFor(() => expect(send()).toBeNull());
  expect(ownWords().value).toBe("");
  expect(around()).toEqual(AGAIN);
  expect(document.activeElement).toBe(document.querySelector(".watch-question"));
  fireEvent.focus(ownWords());
  expect(send().disabled).toBe(true);
});

test("words that couldn't be taken back can be tried again", async () => {
  await open({
    ...UNANSWERED,
    answer: "own_words",
    text_sent: true,
    own_words: "Too loud",
    seen_before: true,
  });
  fireEvent.click(screen.getByRole("button", { name: "Change" }));
  act(() => ownWords().focus());
  fireEvent.change(ownWords(), { target: { value: "" } });
  refuse = true;
  fireEvent.click(send());
  expect(await screen.findByRole("alert")).toBeTruthy();
  expect(send().disabled).toBe(false);
});

test("words from an earlier visit are in the row on Change, and go with a tap", async () => {
  await open({
    ...UNANSWERED,
    answer: "own_words",
    text_sent: true,
    own_words: "Too loud",
    seen_before: true,
  });
  expect(screen.getByText("You said: “Too loud”")).toBeTruthy();

  fireEvent.click(screen.getByRole("button", { name: "Change" }));
  expect(ownWords().value).toBe("Too loud");
  fireEvent.click(screen.getByRole("button", { name: "Yes, I'd post it" }));
  expect(await screen.findByText("It's yours. Post it anywhere.")).toBeTruthy();
  expect(posts).toMatchObject([{ answer: "yes", text: "Too loud" }]);
});

test("a tap sends the words in the row with it, and Change brings them back", async () => {
  await open({ ...UNANSWERED, seen_before: true });
  fireEvent.change(ownWords(), { target: { value: "The clasp is too big" } });
  fireEvent.click(screen.getByRole("button", { name: "Not yet, the product looks wrong" }));
  expect(await screen.findByText("You said: Not yet, the product looks wrong")).toBeTruthy();
  expect(posts).toMatchObject([{ answer: "product_wrong", text: "The clasp is too big" }]);
  expect(screen.getByText("“The clasp is too big”")).toBeTruthy();
  expect(screen.getByText(SENT)).toBeTruthy();
  expect(screen.queryByRole("textbox")).toBeNull();

  // Another answer takes the same words along; the same answer and words are nothing new.
  fireEvent.click(screen.getByRole("button", { name: "Change" }));
  expect(ownWords().value).toBe("The clasp is too big");
  fireEvent.click(send());
  expect(posts).toHaveLength(1);
  fireEvent.click(screen.getByRole("button", { name: "Change" }));
  fireEvent.click(screen.getByRole("button", { name: "Not yet, it's not my style" }));
  expect(await screen.findByText("You said: Not yet, it's not my style")).toBeTruthy();
  expect(posts[1]).toMatchObject({ answer: "not_my_style", text: "The clasp is too big" });

  // Emptied, the row sends none.
  fireEvent.click(screen.getByRole("button", { name: "Change" }));
  fireEvent.change(ownWords(), { target: { value: " " } });
  fireEvent.click(screen.getByRole("button", { name: "Yes, I'd post it" }));
  expect(await screen.findByText("It's yours. Post it anywhere.")).toBeTruthy();
  expect(posts[2]).not.toHaveProperty("text");
});

test("words that couldn't be sent stay in the row", async () => {
  await open({ ...UNANSWERED, seen_before: true });
  refuse = true;
  fireEvent.focus(ownWords());
  fireEvent.change(ownWords(), { target: { value: "Too loud" } });
  fireEvent.click(send());
  expect(await screen.findByRole("alert")).toBeTruthy();
  expect(ownWords().value).toBe("Too loud");
});

test("watching again with no answer changes the words around the question, for good", async () => {
  const page = await open(UNANSWERED);
  page.play();
  page.pause();
  page.wait();
  expect(heading()).toBe(ASKED);
  expect(around()).toEqual(FIRST);
  expect(screen.getByRole("region", { name: ASKED })).toBeTruthy();
  page.wait();

  page.play();
  page.end();
  expect(heading()).toBe(ASKED);
  expect(around()).toEqual(AGAIN);
  page.play();
  page.end();
  expect(around()).toEqual(AGAIN);
});

test("a viewer who played on an earlier visit gets the second words at once", async () => {
  await open({ ...UNANSWERED, seen_before: true });
  expect(around()).toEqual(AGAIN);
});

test("once answered, only the question stays, watched again or being changed", async () => {
  const page = await open(UNANSWERED);
  page.play();
  page.end();
  fireEvent.click(screen.getByRole("button", { name: "Not yet, it's not my style" }));
  await screen.findByText("You said: Not yet, it's not my style");
  expect(heading()).toBe(ASKED);
  expect(around()).toEqual([]);

  page.play();
  page.end();
  expect(around()).toEqual([]);
  fireEvent.click(screen.getByRole("button", { name: "Change" }));
  expect(around()).toEqual([]);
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
  ["own_words", "To change it free, open your own link in Julian's email."],
  ["product_wrong", "To fix it free, open your own link in Julian's email."],
  ["no_video_ads", null],
] as const)("after %s, a viewer not given the link is told where it is", async (answer, line) => {
  await open({
    ...UNANSWERED,
    answer,
    link_in_email: true,
    seen_before: true,
  });

  expect(screen.queryByText(/^To .*open your own link in Julian's email\.$/)?.textContent).toBe(
    line ?? undefined,
  );
  expect(screen.queryByRole("link", { name: /free/ })).toBeNull();
});

const giveFeedback = () => screen.queryByRole("button", { name: "Give feedback" });

test("Give feedback opens the question at any moment, and the video plays on", async () => {
  const page = await open(UNANSWERED);
  page.play();
  const pause = vi.spyOn(page.video, "pause");
  expect(giveFeedback()!.parentElement).toBe(
    screen.getByRole("link", { name: "Download" }).parentElement,
  );
  fireEvent.click(giveFeedback()!);

  expect(heading()).toBe(ASKED);
  expect(giveFeedback()).toBeNull();
  expect(document.activeElement).toBe(screen.getByRole("region", { name: ASKED }));
  page.wait();
  expect(moves).toHaveLength(1);
  expect(pause).not.toHaveBeenCalled();
  expect(page.video.controls).toBe(true);
  // Watching on for the first time is not watching again.
  expect(around()).toEqual(FIRST);

  page.end();
  page.wait();
  expect(moves).toHaveLength(2);
  expect(around()).toEqual(FIRST);
});

test("the second tap of a double tap on Give feedback answers nothing", async () => {
  const page = await open(UNANSWERED);
  page.play();
  fireEvent.click(giveFeedback()!, { detail: 1 });
  const choice = screen.getByRole("button", { name: "Yes, I'd post it" });
  page.wait(350);
  fireEvent.click(choice, { detail: 1 });
  page.wait(300);
  expect(posts).toEqual([]);
  expect(screen.queryByText(/^You said/)).toBeNull();

  fireEvent.click(choice, { detail: 1 });
  expect(await screen.findByText("You said: Yes, I'd post it")).toBeTruthy();
});

test.each([
  ["product_wrong", "Fix it free in AdForge", "fix_free"],
  ["own_words", "Change it free in AdForge", "change_free"],
] as const)("after %s, a press on the last button is reported", async (answer, button, step) => {
  const page = await open({ ...UNANSWERED, answer, shop_link: "/start/abc", seen_before: true });
  fireEvent.click(screen.getByRole("link", { name: button }));
  page.wait(6000);
  await waitFor(() => expect(steps.map((one) => one.step)).toEqual(["opened", step]));
});

test("Give feedback goes once the question comes by itself, and a link with none has no button", async () => {
  const page = await open(UNANSWERED, { state: "none" });
  expect(giveFeedback()).toBeTruthy();
  page.play();
  page.end();
  expect(giveFeedback()).toBeNull();
  page.play();
  expect(giveFeedback()).toBeNull();
  cleanup();

  await open();
  expect(giveFeedback()).toBeNull();
  cleanup();
  await open({ ...UNANSWERED, seen_before: true });
  expect(giveFeedback()).toBeNull();
});

test("a press on an answer right after a late pause by key is an answer", async () => {
  // The question is there already, so the pointer may rest on it while the video plays.
  const page = await open(UNANSWERED);
  page.play();
  page.end();
  page.play();
  const choice = screen.getByRole("button", { name: "Yes, I'd post it" });
  fireEvent.pointerMove(choice, { clientX: 300, clientY: 500 });
  page.pause();
  page.wait();
  fireEvent.click(choice, { detail: 1, clientX: 300, clientY: 500 });
  expect(await screen.findByText("You said: Yes, I'd post it")).toBeTruthy();
});

test("each step in the box is reported with its place in the video, and no words typed", async () => {
  const page = await open({ ...UNANSWERED, shop_link: "/start/abc" });
  page.play();
  page.pause(8);
  page.wait();
  fireEvent.click(screen.getByRole("button", { name: "Keep watching" }));
  page.end();
  fireEvent.click(screen.getByRole("button", { name: "Watch again" }));
  page.video.currentTime = 3;
  fireEvent.change(ownWords(), { target: { value: "T" } });
  fireEvent.change(ownWords(), { target: { value: "Too" } });
  fireEvent.change(ownWords(), { target: { value: "" } });
  fireEvent.click(screen.getByRole("button", { name: "Not yet, it's not my style" }));
  fireEvent.change(await screen.findByLabelText("What should change? (optional)"), {
    target: { value: "secret" },
  });
  fireEvent.click(screen.getByRole("button", { name: "Change" }));
  fireEvent.click(screen.getByRole("button", { name: "Yes, I'd post it" }));
  fireEvent.click(await screen.findByRole("link", { name: "Make another ad free" }));
  page.wait(6000);

  await waitFor(() =>
    expect(steps.map((one) => [one.step, one.box, one.video_at])).toEqual([
      ["opened", undefined, 8],
      ["keep_watching", undefined, 8],
      ["watch_again", undefined, 10],
      ["writing", "own_words", 3],
      ["writing", "follow_up", 3],
      ["change", undefined, 3],
      ["make_another", undefined, 3],
    ]),
  );
  expect(JSON.stringify(steps)).not.toContain("secret");
  expect(posts[0]).toMatchObject({ video_at: 3, page: expect.any(String) });
});

test("a happy viewer who can't download is thanked, not told to post it", async () => {
  await open({ ...UNANSWERED, answer: "yes", seen_before: true }, { state: "none" });
  expect(screen.getByRole("heading", { name: "Thank you for your feedback!" })).toBeTruthy();
  expect(screen.queryByText("It's yours. Post it anywhere.")).toBeNull();
  expect(screen.getByText("✓ Sent to Julian.")).toBeTruthy();
});
