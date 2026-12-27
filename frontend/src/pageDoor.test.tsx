import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { App } from "./App";
import { forgetForTests } from "./pageSeen";

// Spec #2138, "Pages before sign-in, and shared pages": what is done before there is an account,
// and how long a shared video's page stays open.

vi.mock("./screenKeeper", () => ({ keepScreen: () => () => undefined }));

type Told = Record<string, unknown> & { id: string; kind: string };
type Call = { url: string; viewer: string; link?: string; rows: Told[] };

const SHOP = { email: "shop@example.com", is_staff: false, records_activity: true };
const START = {
  state: "ready",
  shop: "Copperline",
  email: "hello@copperline.example",
  product: { search: "found", page: "https://copperline.example/p/1", name: "Cuff", photo: "" },
};

/** Everything the page reported, whole, and each report's body. */
let words: string[];
let sent: Call[];

function serve(signedIn: unknown = null) {
  vi.stubGlobal("fetch", async (url: string, init?: RequestInit) => {
    const path = String(url).split("?")[0];
    if (path.endsWith("/seen/")) {
      words.push(String(init!.body));
      sent.push({ url: path, ...(JSON.parse(String(init!.body)) as Omit<Call, "url">) });
      return new Response(null, { status: 204 });
    }
    if (path === "/api/auth/me/")
      return signedIn ? Response.json(signedIn) : Response.json({}, { status: 401 });
    if (path === "/api/auth/sign-in/") return Response.json(SHOP);
    if (path === "/api/shop-links/token-1/open/") return Response.json(START);
    if (path === "/api/auth/terms/" || path === "/api/terms/")
      return Response.json({ text: "# Terms\n\nBe kind.", updated_at: "2026-12-01T00:00:00Z" });
    if (path === "/api/shared/code-1/")
      return Response.json({ video: "/shared/code-1/video.mp4", download: { state: "open" } });
    return Response.json([]);
  });
}

async function pass(ms: number) {
  await act(async () => {
    await vi.advanceTimersByTimeAsync(ms);
  });
}

async function open(address: string, signedIn: unknown = null) {
  serve(signedIn);
  window.history.replaceState(null, "", address);
  render(<App />);
  await pass(100);
}

/** The rows sent to an address, each as last told. */
function rowsAt(url: string): Told[] {
  const byId = new Map<string, Told>();
  for (const call of sent) if (call.url === url) for (const row of call.rows) byId.set(row.id, row);
  return [...byId.values()];
}
const kinds = (url: string) => rowsAt(url).map((row) => row.kind);

function setVisibility(state: DocumentVisibilityState) {
  Object.defineProperty(document, "visibilityState", { configurable: true, get: () => state });
  document.dispatchEvent(new Event("visibilitychange"));
}

beforeEach(() => {
  vi.useFakeTimers();
  localStorage.clear();
  forgetForTests();
  words = [];
  sent = [];
});

afterEach(() => {
  cleanup();
  forgetForTests();
  setVisibility("visible");
  window.history.replaceState(null, "", "/");
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

test("a shop's own link's page tells its load and presses, with the link", async () => {
  await open("/start/token-1");
  fireEvent.click(screen.getByRole("button", { name: "Make my ad" }));
  await pass(5000);

  expect([...new Set(sent.map((call) => call.url))]).toEqual(["/api/door/seen/"]);
  expect(sent[0].link).toBe("token-1");
  expect(sent[0].viewer).toBe(localStorage.getItem("adforge.watcher"));
  const [loaded, press] = rowsAt("/api/door/seen/");
  expect(loaded).toMatchObject({ kind: "page_loaded", path: "/start/…" });
  expect(press).toMatchObject({ kind: "click", name: "Make my ad", area: "Shop's own link page" });
});

test("the sign-in page tells what was done, never the email or the password", async () => {
  await open("/");
  fireEvent.input(screen.getByLabelText("Email"), { target: { value: "shop@example.com" } });
  fireEvent.input(screen.getByLabelText("Password"), { target: { value: "blue-heron-42" } });
  await pass(5000);

  expect(sent[0].link).toBeUndefined();
  const typed = rowsAt("/api/door/seen/").filter((row) => row.kind === "typing");
  expect(typed.map((row) => [row.name, row.chars])).toEqual([
    ["Email", 16],
    ["Password", null],
  ]);
  expect(words.join()).not.toMatch(/shop@example|blue-heron/);
});

test("an email in the page's own words is not told before sign-in", async () => {
  await open("/");
  const said = document.createElement("p");
  said.textContent = "We sent a link to shop@example.com.";
  document.body.append(said);
  fireEvent.click(said);
  said.remove();
  await pass(5000);

  expect(rowsAt("/api/door/seen/").at(-1)!.name).toBe("We sent a link to …");
});

test("signing in sends what still waits, then the app's recording takes over", async () => {
  await open("/");
  await pass(5000);
  sent = [];
  fireEvent.change(screen.getByLabelText("Email"), { target: { value: "shop@example.com" } });
  fireEvent.change(screen.getByLabelText("Password"), { target: { value: "blue-heron-42" } });
  fireEvent.click(screen.getByRole("button", { name: "Sign in" }));
  await pass(100);
  const door = sent.filter((call) => call.url === "/api/door/seen/").length;
  expect(kinds("/api/door/seen/")).toContain("click");

  fireEvent.click(document.body);
  await pass(35_000);
  expect(sent.filter((call) => call.url === "/api/door/seen/")).toHaveLength(door);
  expect(kinds("/api/seen/")).toContain("click");
  const ids = (url: string) => rowsAt(url).map((row) => row.id);
  expect(ids("/api/seen/").filter((id) => ids("/api/door/seen/").includes(id))).toEqual([]);
});

test("the Terms page records as the app for a signed-in shop, as the door for nobody", async () => {
  await open("/terms");
  await pass(5000);
  expect(kinds("/api/door/seen/")).toEqual(["page_loaded"]);
  cleanup();
  forgetForTests();
  sent = [];
  await open("/terms", SHOP);
  await pass(5000);
  expect(kinds("/api/seen/")).toEqual(["page_loaded"]);
  expect(kinds("/api/door/seen/")).toEqual([]);
});

test.each(["/", "/terms", "/start/token-1", "/reset/uid/token"])(
  "a browser signed in as staff sends nothing from %s",
  async (address) => {
    await open(address, { ...SHOP, is_staff: true });
    fireEvent.click(document.body);
    await pass(31_000);
    expect(sent).toEqual([]);
  },
);

test("a shared video's page tells how long it was on screen, in one growing row", async () => {
  await open("/watch/code-1");
  fireEvent.pointerDown(document.body);
  await pass(26_000);
  const [stay] = rowsAt("/api/shared/code-1/seen/");
  expect(stay).toMatchObject({ kind: "stay", seconds: 20, active_seconds: 5, scrolled: false });

  setVisibility("hidden");
  await pass(60_000);
  fireEvent.wheel(document.body);
  setVisibility("visible");
  fireEvent.wheel(document.body);
  fireEvent.scroll(document);
  await pass(20_000);
  const stays = rowsAt("/api/shared/code-1/seen/");
  expect(stays).toHaveLength(1);
  expect(stays[0].seconds).toBeGreaterThanOrEqual(36);
  expect(stays[0].seconds).toBeLessThan(47);
  expect(stays[0].scrolled).toBe(true);
});
