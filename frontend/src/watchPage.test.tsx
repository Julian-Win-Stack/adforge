import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import type { SharedDownload } from "./api";
import { App } from "./App";
import { forgetForTests } from "./pageSeen";

// Spec #1330: a shared video's link opens a page anyone can use, with no account and no
// sign-in: the video at its full quality, and nothing else of the app. Since spec #2083 it is
// watch only, but for an ad staff sent to one shop.

let asked: string[] = [];
/** The rows the page reported: their kind, or for a step in a box its name. */
let seen: string[] = [];
/** What the card page's opening answers. */
let cardPage: (init?: RequestInit) => Response;

const ASK: SharedDownload = {
  state: "ask",
  shop_link: "https://app.test/start/own",
  box: {
    kind: "card",
    founder_note: "Hi, I'm Julian.",
    video: null,
    lines: ["Add a card to download this ad", "Unlimited videos | Free until we launch."],
    note: "",
    button: "Add your card",
    button_note: "$0 today.",
    small_print: "By adding your card you agree to the {terms}.",
    terms_url: "/terms",
  },
};
const SAVED = "Your card is saved.";

beforeEach(() => {
  asked = [];
  seen = [];
  cardPage = () => new Response(null, { status: 404 });
  forgetForTests();
  window.localStorage.clear();
});

afterEach(() => {
  cleanup();
  vi.useRealTimers();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  window.history.replaceState(null, "", "/");
});

/** Opens `/watch/<code>` with the server answering the link's check with `status`. */
function open(
  code: string,
  status: number,
  download: SharedDownload = { state: "open" },
  query = "",
) {
  vi.stubGlobal("fetch", async (url: string, init?: RequestInit) => {
    if (url.endsWith("/seen/")) {
      const said = JSON.parse(String(init?.body)) as {
        rows: { kind: string; step?: string }[];
      };
      seen.push(...said.rows.map((row) => row.step ?? row.kind));
      return new Response(null, { status: 204 });
    }
    if (url === "/api/touch/") return new Response(null, { status: 204 });
    asked.push(url);
    if (url === `/api/shared/${code}/card/`) return cardPage(init);
    const link = url.split("?")[0] === `/api/shared/${code}/`;
    if (link && status === 200)
      return Response.json({ video: `/shared/${code}/video.mp4`, download });
    return new Response(null, { status: link ? status : 401 });
  });
  window.history.replaceState(null, "", `/watch/${code}${query}`);
  render(<App />);
}

test("a link whose download is open plays the video and offers Download, with no sign-in", async () => {
  open("code-1", 200);
  expect(screen.getByText("Opening the video...")).toBeTruthy();

  const video = (await screen.findByLabelText("Shared video")) as HTMLVideoElement;
  expect(video.tagName).toBe("VIDEO");
  expect(video.getAttribute("src")).toBe("/shared/code-1/video.mp4");
  // Before its first start the round button plays it; the browser's controls come after.
  expect(video.controls).toBe(false);
  expect(video.hasAttribute("playsinline")).toBe(true);
  const download = screen.getByRole("link", { name: "Download" });
  expect(download.getAttribute("href")).toBe("/shared/code-1/video.mp4");
  expect(download.getAttribute("download")).toBe("video.mp4");
  expect(document.title).toBe("Shared video");

  // Nothing else of the app: no question of who is signed in, no sign-in page, no chats.
  expect(asked.map((url) => url.split("?")[0])).toEqual(["/api/shared/code-1/"]);
  expect(screen.queryByRole("button", { name: "Sign in" })).toBeNull();
  expect(screen.queryByRole("navigation", { name: "Chats" })).toBeNull();
});

test("a stopped or unknown link says it no longer works", async () => {
  open("old", 404);

  expect(
    await screen.findByText("This link doesn't work anymore. Ask whoever sent it for a new one."),
  ).toBeTruthy();
  expect(screen.queryByLabelText("Shared video")).toBeNull();
  expect(screen.queryByRole("link", { name: "Download" })).toBeNull();
});

test("when the server can't be reached the page says to reload", async () => {
  open("code-1", 502);

  expect(
    await screen.findByText("Couldn't open the video. Reload the page to try again."),
  ).toBeTruthy();
  expect(asked.map((url) => url.split("?")[0])).toEqual(["/api/shared/code-1/"]);
});

test("the page sends one viewer id, kept in the browser, with every shared link it opens", async () => {
  open("code-1", 200);
  await screen.findByLabelText("Shared video");
  cleanup();
  open("code-2", 200);
  await screen.findByLabelText("Shared video");

  const viewers = asked.map((url) => new URL(url, "http://x").searchParams.get("viewer"));
  expect(viewers[0]).toMatch(/^[A-Za-z0-9-]{8,64}$/);
  expect(viewers).toEqual([viewers[0], viewers[0]]);
  expect(window.localStorage.getItem("adforge.watcher")).toBe(viewers[0]);
});

/** Whether the browser's own right-click menu opens on the video. */
function rightClickOpens(): boolean {
  return fireEvent.contextMenu(screen.getByLabelText("Shared video"));
}

test("a watch-only link has no Download and the browser's own save menus are off", async () => {
  open("code-1", 200, { state: "none" });

  const video = await screen.findByLabelText("Shared video");
  expect(video.getAttribute("controlslist")).toBe("nodownload");
  expect(rightClickOpens()).toBe(false);
  expect(screen.queryByText("Download")).toBeNull();
});

test("an open link leaves the browser's own menus alone", async () => {
  open("code-1", 200);
  const video = await screen.findByLabelText("Shared video");
  expect(video.hasAttribute("controlslist")).toBe(false);
  expect(rightClickOpens()).toBe(true);
});

test("on an ad sent to a shop with no card, Download asks for the card or leads to a free ad", async () => {
  vi.useFakeTimers({ shouldAdvanceTime: true });
  open("code-1", 200, ASK);

  fireEvent.click(await screen.findByRole("button", { name: "Download" }));

  expect(screen.getByRole("heading", { name: "Add a card to download this ad" })).toBeTruthy();
  const free = screen.getByRole("link", { name: "Make your own ad free first" });
  expect(screen.getByText("Hi, I'm Julian.")).toBeTruthy();
  expect(free.getAttribute("href")).toBe("https://app.test/start/own");
  expect(screen.queryByRole("link", { name: "Download" })).toBeNull();
  expect(rightClickOpens()).toBe(false);
  vi.advanceTimersByTime(6000); // When the page sends what it recorded.
  await waitFor(() => expect(seen).toEqual(["download_locked"]));
});

test("the box says what the press needs, and closing it puts Download back", async () => {
  vi.useFakeTimers({ shouldAdvanceTime: true });
  open("code-1", 200, ASK);
  fireEvent.click(await screen.findByRole("button", { name: "Download" }));

  const title = { name: "Add your card to download this ad" };
  expect(screen.getByRole("heading", title)).toBeTruthy();
  expect(document.activeElement).toBe(screen.getByRole("group", title));

  fireEvent.click(screen.getByRole("button", { name: "Close" }));
  expect(screen.queryByRole("group", title)).toBeNull();
  const download = screen.getByRole("button", { name: "Download" });
  expect(document.activeElement).toBe(download);

  fireEvent.click(download);
  expect(screen.getByRole("group", title)).toBeTruthy();
  vi.advanceTimersByTime(6000);
  await waitFor(() => expect(seen).toEqual(["download_locked", "card_closed", "download_locked"]));
});

test("a shop's own link leads its owner to the app, and any other watch-only link doesn't", async () => {
  open("code-1", 200, { state: "none", app_link: "https://app.test/" });
  const link = await screen.findByRole("link", { name: "Open AdForge to download it" });
  expect(link.getAttribute("href")).toBe("https://app.test/");
  expect(link.parentElement?.textContent).toBe("Is this your ad? Open AdForge to download it");
  expect(screen.queryByText("Download")).toBeNull();
  cleanup();

  open("code-2", 200, { state: "none" });
  await screen.findByLabelText("Shared video");
  expect(screen.queryByText(/Is this your ad/)).toBeNull();
});

test("with no link of the shop's own to give, only the card is offered", async () => {
  open("code-1", 200, { ...ASK, shop_link: null });
  fireEvent.click(await screen.findByRole("button", { name: "Download" }));
  expect(screen.getByRole("button", { name: "Add your card" })).toBeTruthy();
  expect(screen.queryByRole("link", { name: "Make your own ad free first" })).toBeNull();
});

test("Add your card opens the card page, sending no email", async () => {
  const assign = vi.fn();
  vi.stubGlobal("location", { ...window.location, assign, pathname: "/watch/code-1", search: "" });
  open("code-1", 200, ASK);
  let sent: unknown;
  cardPage = (init) => {
    sent = JSON.parse(String(init?.body));
    return Response.json({ url: "https://stripe.test/cs_1" }, { status: 201 });
  };

  fireEvent.click(await screen.findByRole("button", { name: "Download" }));
  fireEvent.click(screen.getByRole("button", { name: "Add your card" }));

  await waitFor(() => expect(assign).toHaveBeenCalledWith("https://stripe.test/cs_1"));
  expect(sent).toEqual({ viewer: window.localStorage.getItem("adforge.watcher") });

  // The browser's Back from Stripe brings the page as it was left: the button works again.
  const add = screen.getByRole("button", { name: "Add your card" }) as HTMLButtonElement;
  expect(add.disabled).toBe(true);
  // Closed now, the box would still leave for Stripe.
  const close = screen.getByRole("button", { name: "Close" }) as HTMLButtonElement;
  expect(close.disabled).toBe(true);
  fireEvent(window, new PageTransitionEvent("pageshow", { persisted: true }));
  expect(add.disabled).toBe(false);
});

test("a card page that can't open says so, and the button works again", async () => {
  open("code-1", 200, ASK);
  cardPage = () => new Response(null, { status: 503 });

  fireEvent.click(await screen.findByRole("button", { name: "Download" }));
  const add = screen.getByRole("button", { name: "Add your card" }) as HTMLButtonElement;
  fireEvent.click(add);

  expect((await screen.findByRole("alert")).textContent).toBe(
    "Couldn't open the card page. Try again in a minute.",
  );
  expect(add.disabled).toBe(false);

  fireEvent.click(screen.getByRole("button", { name: "Close" }));
  fireEvent.click(screen.getByRole("button", { name: "Download" }));
  expect(screen.queryByRole("alert")).toBeNull();
});

test("back from Stripe with the card saved, Download is open and says so", async () => {
  open("code-1", 200, { state: "open", card: "saved", line: SAVED }, "?card=tok");

  expect(await screen.findByText(SAVED)).toBeTruthy();
  expect(screen.getByRole("link", { name: "Download" })).toBeTruthy();
  expect(asked[0]).toContain("card=tok");
  // A reload is a plain visit.
  expect(window.location.search).toBe("");
});

test("back from a card page left unfinished, the box is there again", async () => {
  open("code-1", 200, { ...ASK, card: "not_finished" }, "?card=tok");
  expect(await screen.findByRole("button", { name: "Add your card" })).toBeTruthy();
  expect(screen.queryByRole("alert")).toBeNull();
});

test("when the card can't be checked the page says to reload, and a reload checks again", async () => {
  open("code-1", 200, { ...ASK, card: "unknown" }, "?card=tok");
  expect((await screen.findByRole("alert")).textContent).toContain("Reload the page");
  // They may just have paid: nothing lets them pay again.
  expect(screen.queryByRole("button", { name: "Add your card" })).toBeNull();
  expect(screen.queryByText("Download")).toBeNull();
  expect(window.location.search).toBe("?card=tok");
});

test("when no card is asked for any more, Add your card opens Download of the clean video", async () => {
  open("code-1", 200, ASK);
  fireEvent.click(await screen.findByRole("button", { name: "Download" }));
  vi.stubGlobal("fetch", async (url: string) =>
    url.endsWith("/card/")
      ? new Response(null, { status: 404 })
      : Response.json({ video: "/shared/code-1/video.mp4", download: { state: "open" } }),
  );
  fireEvent.click(screen.getByRole("button", { name: "Add your card" }));

  const download = await screen.findByRole("link", { name: "Download" });
  expect(download.getAttribute("href")).toBe("/shared/code-1/video.mp4");
  expect(rightClickOpens()).toBe(true);
});
