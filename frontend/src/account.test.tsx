import { act, cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { App } from "./App";
import type { CardTotals, ChargePreview, Offer, OfferSettings, Person, Session } from "./api";

const NOW = "2026-09-20T10:00:00Z";
const CSRF = "csrf-from-cookie";

type Account = { email: string; password: string; is_staff: boolean; confirmed?: boolean };
type Stored = Session & { owner: string };

/** Stands in for Django's /api/auth/ endpoints and the sessions they guard, as the accounts
 * spec writes them: every /api/ call needs a signed-in person (401 otherwise), a shop owner
 * sees only their own chats, and staff see every chat with `owner_email` on the others. */
function fakeBackend() {
  const accounts: Account[] = [];
  const sessions: Stored[] = [];
  // An emailed invite has an email and is used once; the shared sign-up link has none and
  // stays live until staff make a new one.
  const invites = new Map<string, { email: string | null; used: boolean }>();
  let sharedLinks = 0;
  let onePersonLinks = 0;
  // What the server mailed, by kind and address; the links in them are these tokens.
  const mailed: { kind: "confirm" | "reset"; to: string }[] = [];
  const confirmLinks = new Map<string, string>();
  const resetLinks = new Map<string, { email: string; used: boolean }>();
  const requests: { method: string; url: string; headers: Record<string, string> }[] = [];
  // The accounts staff see on People (spec #1535), open asks first.
  const people: Person[] = [];
  // The founding offer staff edit on the Offer page (spec #1544), and its Terms.
  const offer: Offer = {
    settings: { ...STARTING_OFFER },
    terms_version: 1,
    terms_saved_at: "2026-12-10T19:00:00Z",
    launched_at: null,
    free_ads: 3,
  };
  const offerSaves: object[] = [];
  // The card totals at the top of People, or null while the founding offer is off.
  let totals: CardTotals | null = null;
  // Stripe doesn't answer Remove card: the card is still removed here.
  let stripeDown = false;
  // Charge the cards (spec #1544): what a press charges, null while the offer is off, and
  // what a run does to the rows and totals when it ends (at the next look after the press).
  let charge: ChargePreview | null = null;
  let chargeRun: (() => void) | null = null;
  let signedIn: Account | null = null;
  // Answers given once, ahead of the usual ones, by "METHOD path": a status, or "down" for
  // a server that can't be reached.
  const once = new Map<string, { answer: number | "down"; body?: object }>();

  const me = (account: Account) => ({ email: account.email, is_staff: account.is_staff });
  const json = (init?: RequestInit) => JSON.parse(String(init?.body ?? "{}"));

  vi.stubGlobal("fetch", async (url: string, init?: RequestInit) => {
    const method = init?.method ?? "GET";
    const headers = { ...((init?.headers ?? {}) as Record<string, string>) };
    requests.push({ method, url, headers });
    const path = new URL(url, "http://app.example").pathname;
    const forced = once.get(`${method} ${path}`);
    if (forced !== undefined) {
      once.delete(`${method} ${path}`);
      if (forced.answer === "down") throw new TypeError("Failed to fetch");
      return Response.json(forced.body ?? { detail: "Forced." }, { status: forced.answer });
    }

    if (path === "/api/auth/me/") {
      document.cookie = `csrftoken=${CSRF}; path=/`; // As Django hands it out.
      return signedIn ? Response.json(me(signedIn)) : Response.json({}, { status: 401 });
    }
    if (path === "/api/auth/sign-in/" && method === "POST") {
      const { email, password } = json(init);
      const account = accounts.find(
        (one) => one.email === String(email).toLowerCase() && one.password === password,
      );
      if (!account) {
        return Response.json({ detail: "That email and password don't match." }, { status: 400 });
      }
      if (account.confirmed === false) {
        mailed.push({ kind: "confirm", to: account.email });
        const detail = `Confirm your email first. We sent a link to ${account.email}.`;
        return Response.json({ detail, confirm: true }, { status: 403 });
      }
      signedIn = account;
      return Response.json(me(account));
    }
    if (path === "/api/auth/sign-out/" && method === "POST") {
      signedIn = null;
      return new Response(null, { status: 204 });
    }
    const invite = path.match(/^\/api\/auth\/invites\/([^/]+)\/$/);
    if (invite) {
      const found = invites.get(invite[1]);
      if (!found || found.used) return Response.json({ detail: "Not found." }, { status: 404 });
      if (method === "GET") return Response.json({ email: found.email });
      const sent = json(init);
      if (found.email === null) {
        const email = String(sent.email ?? "").toLowerCase();
        if (accounts.some((one) => one.email === email)) {
          const taken = "That email already has an account. Sign in instead.";
          return Response.json({ email: [taken] }, { status: 400 });
        }
        accounts.push({ email, password: sent.password, is_staff: false, confirmed: false });
        mailed.push({ kind: "confirm", to: email });
        return Response.json({ email, confirm: true }, { status: 201 });
      }
      const account = { email: found.email, password: sent.password, is_staff: false };
      accounts.push(account);
      found.used = true;
      signedIn = account;
      return Response.json(me(account));
    }
    if (path === "/api/auth/confirm/resend/" && method === "POST") {
      const email = String(json(init).email).toLowerCase();
      if (accounts.some((one) => one.email === email && one.confirmed === false)) {
        mailed.push({ kind: "confirm", to: email });
      }
      return new Response(null, { status: 204 });
    }
    const confirm = path.match(/^\/api\/auth\/confirm\/([^/]+)\/$/);
    if (confirm && method === "POST") {
      const account = accounts.find((one) => one.email === confirmLinks.get(confirm[1]));
      if (!account || account.confirmed !== false) {
        return Response.json({ detail: "Not found." }, { status: 404 });
      }
      account.confirmed = true;
      signedIn = account;
      return Response.json(me(account));
    }
    if (path === "/api/auth/password-reset/" && method === "POST") {
      const email = String(json(init).email).toLowerCase();
      if (accounts.some((one) => one.email === email)) mailed.push({ kind: "reset", to: email });
      return new Response(null, { status: 204 });
    }
    const reset = path.match(/^\/api\/auth\/password-reset\/([^/]+)\/([^/]+)\/$/);
    if (reset) {
      const link = resetLinks.get(`${reset[1]}/${reset[2]}`);
      if (!link || link.used) return Response.json({ detail: "Not found." }, { status: 404 });
      if (method === "GET") return Response.json({ email: link.email });
      const account = accounts.find((one) => one.email === link.email)!;
      account.password = json(init).password;
      account.confirmed = true;
      link.used = true;
      signedIn = account;
      return Response.json(me(account));
    }
    if (path === "/api/auth/sign-up-link/") {
      if (!signedIn?.is_staff) return Response.json({}, { status: 403 });
      if (method === "POST" || sharedLinks === 0) {
        invites.forEach((one) => {
          if (one.email === null) one.used = true;
        });
        sharedLinks += 1;
        invites.set(`shared-${sharedLinks}`, { email: null, used: false });
      }
      const link = `https://app.example/invite/shared-${sharedLinks}`;
      return Response.json({ link }, { status: method === "POST" ? 201 : 200 });
    }
    if (path === "/api/auth/one-person-links/" && method === "POST") {
      if (!signedIn?.is_staff) return Response.json({}, { status: 403 });
      onePersonLinks += 1;
      invites.set(`one-${onePersonLinks}`, { email: null, used: false });
      const link = `https://app.example/invite/one-${onePersonLinks}`;
      return Response.json({ link }, { status: 201 });
    }
    if (path === "/api/auth/people/" && method === "GET") {
      if (!signedIn?.is_staff) return Response.json({}, { status: 403 });
      return Response.json(people);
    }
    const freeAds = path.match(/^\/api\/auth\/people\/(\d+)\/free-ads\/$/);
    if (freeAds && method === "POST") {
      if (!signedIn?.is_staff) return Response.json({}, { status: 403 });
      const row = people.find((one) => one.id === Number(freeAds[1]))!;
      const by = (json(init) as { by: 1 | -1 }).by;
      Object.assign(row, {
        free_ads: row.free_ads + by,
        ads_left: row.ads_left + by,
        ceiling_usd: (Number(row.ceiling_usd) + 20 * by).toFixed(2),
        paused: false,
        asked_at: by > 0 ? null : row.asked_at,
      });
      return Response.json(row);
    }
    const ownPrice = path.match(/^\/api\/auth\/people\/(\d+)\/price\/$/);
    if (ownPrice && method === "POST") {
      if (!signedIn?.is_staff) return Response.json({}, { status: 403 });
      const row = people.find((one) => one.id === Number(ownPrice[1]))!;
      const price = (json(init) as { price: number | null }).price;
      Object.assign(row, { own_price: price, price: price ?? row.normal_price });
      return Response.json(row);
    }
    if (path === "/api/auth/people/cards/" && method === "GET") {
      if (!signedIn?.is_staff) return Response.json({}, { status: 403 });
      return totals ? Response.json(totals) : Response.json({}, { status: 404 });
    }
    if (path === "/api/auth/people/charge/") {
      if (!signedIn?.is_staff) return Response.json({}, { status: 403 });
      if (charge === null) return Response.json({}, { status: 404 });
      if (method === "POST") {
        charge = { ...charge, running: true, launched_at: charge.launched_at ?? NOW };
        return Response.json(charge, { status: 202 });
      }
      if (charge.running) {
        chargeRun?.();
        charge = { ...charge, running: false, cards: 0, total_usd: 0 };
        return Response.json({ ...charge, running: true });
      }
      return Response.json(charge);
    }
    const chargeOne = path.match(/^\/api\/auth\/people\/(\d+)\/charge-card\/$/);
    if (chargeOne && method === "POST") {
      if (!signedIn?.is_staff) return Response.json({}, { status: 403 });
      const row = people.find((one) => one.id === Number(chargeOne[1]))!;
      if (stripeDown) return Response.json({ ...row, detail: "Press Charge again." });
      if (json(init).price !== row.price)
        return Response.json({ ...row, detail: "Its price changed." });
      row.card = { ...row.card!, state: "paid", at: NOW };
      if (totals) {
        const paid_usd = totals.paid_usd + row.price!;
        totals = { ...totals, on_file: totals.on_file - 1, paid: totals.paid + 1, paid_usd };
      }
      return Response.json(row);
    }
    const cardOff = path.match(/^\/api\/auth\/people\/(\d+)\/remove-card\/$/);
    if (cardOff && method === "POST") {
      if (!signedIn?.is_staff) return Response.json({}, { status: 403 });
      const row = people.find((one) => one.id === Number(cardOff[1]))!;
      row.card = { ...row.card!, state: "removed", at: NOW };
      if (stripeDown) {
        return Response.json({
          ...row,
          detail: "Removed here, so it will never be charged. Stripe didn't answer.",
        });
      }
      if (totals) totals = { ...totals, on_file: totals.on_file - 1, taken: totals.taken - 1 };
      return Response.json(row);
    }
    if (path === "/api/auth/card/check/" && method === "POST") {
      return Response.json({
        saved_line: "Your card is saved. You have unlimited video ads, free until launch day.",
        ad_limit: null,
      });
    }
    if (path === "/api/auth/terms/" && method === "GET") {
      const filled = offer.settings.terms.replaceAll("{price}", `$${offer.settings.price}`);
      return Response.json({ text: filled, updated_at: offer.terms_saved_at });
    }
    if (path === "/api/auth/offer/video/")
      return Response.json({ saved: null, making: false, problem: "", watched: [] });
    if (path === "/api/auth/offer/") {
      if (!signedIn?.is_staff) return Response.json({}, { status: signedIn ? 403 : 401 });
      if (method === "PUT") {
        const sent = json(init) as Partial<OfferSettings> & { terms_version: number };
        offerSaves.push(sent);
        const wrong = Object.entries(sent).find(
          ([, value]) => typeof value === "string" && value.includes("{pirce}"),
        );
        if (wrong) {
          const detail = "Button after launch has {pirce}, which isn't a placeholder here.";
          return Response.json({ detail, field: wrong[0] }, { status: 400 });
        }
        const changes: Partial<OfferSettings> = { ...sent };
        delete (changes as { terms_version?: number }).terms_version;
        if (changes.terms !== undefined && changes.terms !== offer.settings.terms)
          offer.terms_version += 1;
        offer.settings = { ...offer.settings, ...changes };
      }
      return Response.json(offer);
    }
    if (path === "/api/auth/invites/" && method === "POST") {
      if (!signedIn?.is_staff) return Response.json({}, { status: 403 });
      invites.set("new-token", { email: json(init).email, used: false });
      return Response.json({ link: "https://app.example/invite/new-token" }, { status: 201 });
    }

    if (signedIn === null) return Response.json({ detail: "Sign in." }, { status: 401 });
    const viewer = signedIn;
    const visible = sessions.filter((one) => viewer.is_staff || one.owner === viewer.email);
    if (path === "/api/sessions/" && method === "GET") {
      return Response.json(
        visible.map(({ owner, ...session }) => ({
          ...session,
          ...(viewer.is_staff && { owner_email: owner === viewer.email ? null : owner }),
        })),
      );
    }
    if (path === "/api/folders/" && method === "GET") return Response.json([]);
    const poll = path.match(/^\/api\/sessions\/([\w-]+)\/messages\/$/);
    if (poll) {
      const session = visible.find((one) => one.id === poll[1]);
      if (!session) return Response.json({ detail: "Not found." }, { status: 404 });
      return Response.json([], {
        headers: { "X-Session-Name": encodeURIComponent(session.name) },
      });
    }
    if (path.match(/^\/api\/sessions\/[\w-]+\/scenes\/$/)) return Response.json([]);
    if (path.match(/^\/api\/sessions\/[\w-]+\/$/) && method === "PATCH") {
      const id = path.split("/")[3];
      const session = visible.find((one) => one.id === id)!;
      session.name = json(init).name;
      return Response.json(session);
    }
    throw new Error(`Unexpected request: ${method} ${url}`);
  });

  return {
    requests,
    mailed,
    offerSaves,
    account(email: string, password: string, is_staff = false, confirmed = true) {
      accounts.push({ email, password, is_staff, confirmed });
    },
    /** The link `/confirm/<token>` confirms `email`. */
    confirmLink(token: string, email: string) {
      confirmLinks.set(token, email);
    },
    /** The link `/reset/<key>` resets `email`'s password, once. */
    resetLink(key: string, email: string) {
      resetLinks.set(key, { email, used: false });
    },
    passwordOf(email: string) {
      return accounts.find((one) => one.email === email)?.password;
    },
    signIn(email: string) {
      signedIn = accounts.find((one) => one.email === email)!;
    },
    /** The session ends on the server, as when it runs out. */
    /** The next `method path` call gets this status, or fails to reach the server. */
    answerOnce(call: string, answer: number | "down", body?: object) {
      once.set(call, { answer, body });
    },
    endSession() {
      signedIn = null;
    },
    invite(token: string, email: string | null, used = false) {
      invites.set(token, { email, used });
    },
    person(row: Person) {
      people.push(row);
    },
    cardTotals(found: CardTotals) {
      totals = found;
    },
    stripeIsDown() {
      stripeDown = true;
    },
    /** The founding offer is on: a press of Charge the cards charges this, and the run
     * ends by `run`. */
    charges(found: Omit<ChargePreview, "running" | "launched_at">, run: () => void) {
      charge = { ...found, running: false, launched_at: null };
      chargeRun = run;
    },
    /** A chat deleted elsewhere. */
    forget(name: string) {
      sessions.splice(
        sessions.findIndex((one) => one.name === name),
        1,
      );
    },
    session(name: string, owner: string) {
      sessions.unshift({ id: `session-${sessions.length + 1}`, name, created_at: NOW, owner });
    },
  };
}

const STARTING_OFFER: OfferSettings = {
  ads_a_month: 30,
  price: 20,
  spots: 20,
  before_founder_note: "Hi, I'm Julian.\nIf {price} is a problem, email me.",
  before_lines: [
    "First {spots} shops:",
    "{ads} free video ads now | Free until the day we launch, in a few weeks.",
    "Then {price}, one time | You pay {price} once, on the day we launch.",
  ].join("\n"),
  before_note: "Why so cheap? That is why only {spots} shops get this.",
  before_button: "Add your card",
  before_button_note: "You are not charged today.",
  before_small_print: "By adding your card you agree to the {terms}.",
  after_founder_note: "Pay {price} and I work for you.",
  after_lines: "First {spots} shops:\n{price}, one time | You pay {price} once today.",
  after_note: "Why so cheap? That is why only {spots} shops get this.",
  after_button: "Pay {price}",
  after_button_note: "",
  after_small_print: "By paying you agree to the {terms}.",
  saved_line: "Your card is saved. You have unlimited video ads, free until launch day.",
  failed_line: "We couldn't charge your card. Pay {price} to keep your {ads} ads a month.",
  failed_button: "Pay {price}",
  receipt_subject: "Your AdForge receipt",
  receipt_body: "We charged your card {price} today.",
  failed_subject: "We couldn't charge your card",
  failed_body: "You can pay here: {link}",
  terms: [
    "# AdForge Terms of Service",
    "These Terms are an agreement between you and **AdForge**.",
    "## 5. Founding Shop Offer, fees and payment",
    "A single payment of {price} on Launch Day.",
  ].join("\n\n"),
  preview_mark: false,
};

function setup() {
  return userEvent.setup({ advanceTimers: vi.advanceTimersByTime });
}

async function shownSidebar() {
  return within(await screen.findByRole("navigation", { name: "Chats" }));
}

function sidebar() {
  return within(screen.getByRole("navigation", { name: "Chats" }));
}

/** The open chat's title in the top bar. */
function chatTitle() {
  return document.querySelector(".chat-title")?.textContent ?? null;
}

async function signInWith(user: ReturnType<typeof setup>, email: string, password: string) {
  await user.type(await screen.findByLabelText("Email"), email);
  await user.type(screen.getByLabelText("Password"), password);
  await user.click(screen.getByRole("button", { name: "Sign in" }));
}

beforeEach(() => {
  vi.useFakeTimers({ shouldAdvanceTime: true });
  vi.setSystemTime(new Date(NOW));
  localStorage.clear();
  document.cookie = `csrftoken=${CSRF}; path=/`;
  window.history.replaceState(null, "", "/");
});

afterEach(() => {
  cleanup();
  vi.useRealTimers();
  vi.unstubAllGlobals();
  vi.unstubAllEnvs();
  sessionStorage.clear();
  document.cookie = "csrftoken=; expires=Thu, 01 Jan 1970 00:00:00 GMT; path=/";
});

test("signed out, only the sign-in page shows; the right password opens the app", async () => {
  const backend = fakeBackend();
  backend.account("aryi@shop.example", "pearls-forever");
  backend.session("Pearl studs", "aryi@shop.example");
  const user = setup();
  render(<App />);

  expect(await screen.findByRole("heading", { name: "AdForge" })).toBeTruthy();
  expect(screen.getByText("Turn your product page into a video ad.")).toBeTruthy();
  expect(screen.getByRole("button", { name: "Forgot your password?" })).toBeTruthy();
  expect(screen.queryByRole("navigation", { name: "Chats" })).toBeNull();
  expect(backend.requests.some((r) => r.url === "/api/sessions/")).toBe(false);

  await signInWith(user, "Aryi@shop.example", "pearls-forever");

  expect(await (await shownSidebar()).findByRole("button", { name: "Pearl studs" })).toBeTruthy();
  expect(screen.queryByRole("button", { name: "Sign in" })).toBeNull();
});

test("on a touch screen Return in the sign-in form still signs in", async () => {
  vi.stubGlobal("matchMedia", (query: string) => ({ matches: query === "(pointer: coarse)" }));
  const backend = fakeBackend();
  backend.account("aryi@shop.example", "pearls-forever");
  backend.session("Pearl studs", "aryi@shop.example");
  const user = setup();
  render(<App />);

  await user.type(await screen.findByLabelText("Email"), "aryi@shop.example");
  await user.type(screen.getByLabelText("Password"), "pearls-forever{Enter}");

  expect(await (await shownSidebar()).findByRole("button", { name: "Pearl studs" })).toBeTruthy();
});

test("a wrong password shows the server's words and keeps the sign-in page", async () => {
  const backend = fakeBackend();
  backend.account("aryi@shop.example", "pearls-forever");
  const user = setup();
  render(<App />);

  await signInWith(user, "aryi@shop.example", "wrong-one");

  expect((await screen.findByRole("alert")).textContent).toBe(
    "That email and password don't match.",
  );
  expect(screen.queryByRole("navigation", { name: "Chats" })).toBeNull();
});

test("an invite link shows its email, and choosing a password opens the app", async () => {
  const backend = fakeBackend();
  backend.invite("tok-123", "hilla@shop.example");
  window.history.replaceState(null, "", "/invite/tok-123");
  const user = setup();
  render(<App />);

  expect(await screen.findByRole("heading", { name: "Welcome to AdForge" })).toBeTruthy();
  expect(screen.getByText("Choose a password for hilla@shop.example.")).toBeTruthy();
  await user.type(screen.getByLabelText("Password"), "a-long-password");
  await user.click(screen.getByRole("button", { name: "Start" }));

  expect(await screen.findByRole("navigation", { name: "Chats" })).toBeTruthy();
  expect(window.location.pathname).toBe("/");
  const accepted = backend.requests.find(
    (r) => r.method === "POST" && r.url === "/api/auth/invites/tok-123/",
  );
  expect(accepted?.headers["X-CSRFToken"]).toBe(CSRF);
});

test("an expired or used invite link says so", async () => {
  const backend = fakeBackend();
  backend.invite("old", "hilla@shop.example", true);
  window.history.replaceState(null, "", "/invite/old");
  render(<App />);

  expect(
    await screen.findByText("This invite link has expired or was already used. Ask for a new one."),
  ).toBeTruthy();
  expect(screen.queryByRole("button", { name: "Start" })).toBeNull();
});

test("a 401 while using the app brings back sign-in, then the same chat", async () => {
  const backend = fakeBackend();
  backend.account("aryi@shop.example", "pearls-forever");
  backend.session("Pearl studs", "aryi@shop.example");
  backend.session("Gold hoops", "aryi@shop.example");
  backend.signIn("aryi@shop.example");
  const user = setup();
  render(<App />);

  await user.click(await (await shownSidebar()).findByRole("button", { name: "Pearl studs" }));
  await waitFor(() => expect(chatTitle()).toBe("Pearl studs"));

  backend.endSession();
  // The chat asks for new messages every few seconds; that call meets the 401.
  await vi.advanceTimersByTimeAsync(10_000);
  expect(await screen.findByRole("button", { name: "Sign in" })).toBeTruthy();

  await signInWith(user, "aryi@shop.example", "pearls-forever");
  await waitFor(() => expect(chatTitle()).toBe("Pearl studs"));
});

test("every unsafe call carries the CSRF token from the cookie", async () => {
  const backend = fakeBackend();
  backend.account("aryi@shop.example", "pearls-forever");
  backend.session("Pearl studs", "aryi@shop.example");
  const user = setup();
  render(<App />);

  await signInWith(user, "aryi@shop.example", "pearls-forever");
  const chats = await shownSidebar();
  const row = (await chats.findByRole("button", { name: "Pearl studs" })).closest("li")!;
  await user.click(within(row).getByRole("button", { name: "Chat options" }));
  await user.click(screen.getByRole("menuitem", { name: "Rename" }));
  const box = sidebar().getByLabelText("Chat name");
  await user.clear(box);
  await user.type(box, "Studs{Enter}");
  await (await shownSidebar()).findByRole("button", { name: "Studs" });

  const unsafe = backend.requests.filter((r) => r.method !== "GET");
  // The page's record of what was done before sign-in (spec #2138) has its own tests.
  const asked = unsafe.filter((r) => r.url !== "/api/door/seen/");
  expect(asked.map((r) => `${r.method} ${r.url}`)).toEqual([
    "POST /api/auth/sign-in/",
    "PATCH /api/sessions/session-1/",
  ]);
  for (const request of unsafe) expect(request.headers["X-CSRFToken"]).toBe(CSRF);
  const safe = backend.requests.filter((r) => r.method === "GET");
  for (const request of safe) expect(request.headers["X-CSRFToken"]).toBeUndefined();
});

test("staff can invite someone and see other owners' chats under their email", async () => {
  const backend = fakeBackend();
  backend.account("julian@adforge.example", "staff-password", true);
  backend.session("Aryi's pearls", "aryi@shop.example");
  backend.session("Hilla's ring", "hilla@shop.example");
  backend.session("My test chat", "julian@adforge.example");
  backend.signIn("julian@adforge.example");
  const user = setup();
  render(<App />);

  const own = await screen.findByRole("region", { name: "Not in a folder" });
  expect(await within(own).findByRole("button", { name: "My test chat" })).toBeTruthy();
  expect(within(own).queryByRole("button", { name: "Aryi's pearls" })).toBeNull();
  const aryi = sidebar().getByRole("region", { name: "aryi@shop.example" });
  expect(within(aryi).getByRole("button", { name: "Aryi's pearls" })).toBeTruthy();
  const hilla = sidebar().getByRole("region", { name: "hilla@shop.example" });
  expect(within(hilla).getByRole("button", { name: "Hilla's ring" })).toBeTruthy();

  await user.click(sidebar().getByRole("button", { name: "Account options" }));
  await user.click(screen.getByRole("menuitem", { name: "Invite or reset password" }));
  const dialog = within(await screen.findByRole("dialog", { name: "Invite or reset password" }));

  // The shared sign-up link shows at once, to copy.
  const shared = await dialog.findByLabelText("Sign-up link");
  expect((shared as HTMLInputElement).value).toBe("https://app.example/invite/shared-1");
  expect(dialog.getByText("Anyone with this link can make an account.")).toBeTruthy();
  await user.click(dialog.getAllByRole("button", { name: "Copy" })[0]);
  expect(await navigator.clipboard.readText()).toBe("https://app.example/invite/shared-1");
  expect(await dialog.findByRole("button", { name: "Copied" })).toBeTruthy();

  // A new link replaces it; the old one stops working.
  expect(dialog.getByText("The old link stops working.")).toBeTruthy();
  await user.click(dialog.getByRole("button", { name: "Make a new link" }));
  await waitFor(() =>
    expect((dialog.getByLabelText("Sign-up link") as HTMLInputElement).value).toBe(
      "https://app.example/invite/shared-2",
    ),
  );
  expect(dialog.getByRole("button", { name: "Copy" })).toBeTruthy();

  // A link for one person: a new one each click, beside the shared link.
  expect(dialog.getByText("Works for one person, once, for 14 days.")).toBeTruthy();
  expect(dialog.queryByLabelText("One-person link")).toBeNull();
  await user.click(dialog.getByRole("button", { name: "Make link" }));
  const one = await dialog.findByLabelText("One-person link");
  expect((one as HTMLInputElement).value).toBe("https://app.example/invite/one-1");
  await user.click(dialog.getAllByRole("button", { name: "Copy" })[1]);
  expect(await navigator.clipboard.readText()).toBe("https://app.example/invite/one-1");
  await user.click(dialog.getByRole("button", { name: "Make link" }));
  await waitFor(() =>
    expect((dialog.getByLabelText("One-person link") as HTMLInputElement).value).toBe(
      "https://app.example/invite/one-2",
    ),
  );
  expect((dialog.getByLabelText("Sign-up link") as HTMLInputElement).value).toBe(
    "https://app.example/invite/shared-2",
  );

  // A one-use reset link for a typed email, as before.
  await user.type(dialog.getByLabelText("Email"), "new@shop.example");
  await user.click(dialog.getByRole("button", { name: "Make reset link" }));
  const reset = await dialog.findByLabelText("Reset link");
  expect((reset as HTMLInputElement).value).toBe("https://app.example/invite/new-token");
  expect(
    dialog.getByText("Works once, for 14 days. Send it to new@shop.example yourself."),
  ).toBeTruthy();
  const posted = backend.requests.find(
    (r) => r.method === "POST" && r.url === "/api/auth/invites/",
  );
  expect(posted).toBeTruthy();
});

test("the shared sign-up link lets a person type their email and password", async () => {
  const backend = fakeBackend();
  backend.invite("shared", null);
  window.history.replaceState(null, "", "/invite/shared");
  const user = setup();
  render(<App />);

  expect(await screen.findByText("Create your account.")).toBeTruthy();
  expect(screen.getByRole("heading", { name: "Welcome to AdForge" })).toBeTruthy();
  const email = screen.getByLabelText("Email") as HTMLInputElement;
  const password = screen.getByLabelText("Password") as HTMLInputElement;
  expect(email.autocomplete).toBe("username");
  expect(password.autocomplete).toBe("new-password");
  await user.type(email, "Hilla@Shop.example");
  await user.type(password, "a long password");
  await user.click(screen.getByRole("button", { name: "Create account" }));

  // Nothing opens until the emailed link is clicked.
  expect(
    await screen.findByText("Check your email. We sent a link to hilla@shop.example."),
  ).toBeTruthy();
  expect(screen.queryByRole("navigation", { name: "Chats" })).toBeNull();
  expect(backend.mailed).toEqual([{ kind: "confirm", to: "hilla@shop.example" }]);

  await user.click(screen.getByRole("button", { name: "Send again" }));
  expect(await screen.findByText("Sent. It can take a minute to arrive.")).toBeTruthy();
  expect(backend.mailed).toHaveLength(2);
  const again = backend.requests.find((r) => r.url === "/api/auth/confirm/resend/");
  expect(again?.headers["X-CSRFToken"]).toBe(CSRF);
});

test("the shared sign-up link shows the server's words for an email in use", async () => {
  const backend = fakeBackend();
  backend.account("aryi@shop.example", "her-password", false);
  backend.invite("shared", null);
  window.history.replaceState(null, "", "/invite/shared");
  const user = setup();
  render(<App />);

  await user.type(await screen.findByLabelText("Email"), "aryi@shop.example");
  await user.type(screen.getByLabelText("Password"), "a long password");
  await user.click(screen.getByRole("button", { name: "Create account" }));
  expect(
    await screen.findByText("That email already has an account. Sign in instead."),
  ).toBeTruthy();
  expect(screen.getByRole("button", { name: "Create account" })).toBeTruthy();
});

test("a shop owner sees neither Invite someone nor anyone else's chats", async () => {
  const backend = fakeBackend();
  backend.account("aryi@shop.example", "pearls-forever");
  backend.session("Aryi's pearls", "aryi@shop.example");
  backend.session("Hilla's ring", "hilla@shop.example");
  backend.signIn("aryi@shop.example");
  const user = setup();
  render(<App />);

  expect(await (await shownSidebar()).findByRole("button", { name: "Aryi's pearls" })).toBeTruthy();
  expect(sidebar().queryByRole("button", { name: "Hilla's ring" })).toBeNull();
  await user.click(sidebar().getByRole("button", { name: "Account options" }));
  expect(screen.queryByRole("menuitem", { name: "Invite or reset password" })).toBeNull();
  expect(screen.getByRole("menuitem", { name: "Sign out" })).toBeTruthy();
});

test("Sign out goes back to the sign-in page", async () => {
  const backend = fakeBackend();
  backend.account("aryi@shop.example", "pearls-forever");
  backend.signIn("aryi@shop.example");
  const user = setup();
  render(<App />);

  await user.click(await (await shownSidebar()).findByRole("button", { name: "Account options" }));
  await user.click(screen.getByRole("menuitem", { name: "Sign out" }));

  expect(await screen.findByRole("button", { name: "Sign in" })).toBeTruthy();
  expect(screen.queryByRole("navigation", { name: "Chats" })).toBeNull();
  expect(backend.requests.some((r) => r.url === "/api/auth/sign-out/")).toBe(true);
});

test("the account's email shows in the sidebar", async () => {
  const backend = fakeBackend();
  backend.account("aryi@shop.example", "pearls-forever");
  backend.signIn("aryi@shop.example");
  render(<App />);

  expect(await (await shownSidebar()).findByText("aryi@shop.example")).toBeTruthy();
});

test("a typed message survives the session ending and signing in again", async () => {
  const backend = fakeBackend();
  backend.account("aryi@shop.example", "pearls-forever");
  backend.session("Pearl studs", "aryi@shop.example");
  backend.signIn("aryi@shop.example");
  const user = setup();
  render(<App />);

  await user.click(await (await shownSidebar()).findByRole("button", { name: "Pearl studs" }));
  await user.type(await screen.findByLabelText("Message"), "Make the earrings sparkle");
  backend.endSession();
  await vi.advanceTimersByTimeAsync(10_000);
  await signInWith(user, "aryi@shop.example", "pearls-forever");

  const box = (await screen.findByLabelText("Message")) as HTMLTextAreaElement;
  expect(box.value).toBe("Make the earrings sparkle");
  await waitFor(() => expect(chatTitle()).toBe("Pearl studs"));
});

test("someone else signing in after the session ended starts on a new chat", async () => {
  const backend = fakeBackend();
  backend.account("aryi@shop.example", "pearls-forever");
  backend.account("hilla@shop.example", "gold-hoops-99");
  backend.session("Pearl studs", "aryi@shop.example");
  backend.signIn("aryi@shop.example");
  // Aryi's watched videos, as this browser kept them (spec #1754).
  localStorage.setItem(
    "adforge-watched-videos",
    JSON.stringify({
      owner: "aryi@shop.example",
      videos: { "http://localhost:3000/media/ad.mp4": { bytes: 1, opened: 1 } },
    }),
  );
  const user = setup();
  render(<App />);

  await user.click(await (await shownSidebar()).findByRole("button", { name: "Pearl studs" }));
  backend.endSession();
  await vi.advanceTimersByTimeAsync(10_000);
  await signInWith(user, "hilla@shop.example", "gold-hoops-99");

  expect(await (await shownSidebar()).findByText("hilla@shop.example")).toBeTruthy();
  expect(sidebar().queryByRole("button", { name: "Pearl studs" })).toBeNull();
  expect(chatTitle()).toBe("New chat");
  // Hilla never gets Aryi's watched videos.
  expect(JSON.parse(localStorage.getItem("adforge-watched-videos")!)).toEqual({
    owner: "hilla@shop.example",
    videos: {},
  });
});

test("too many sign-in tries says to wait", async () => {
  const backend = fakeBackend();
  backend.account("aryi@shop.example", "pearls-forever");
  backend.answerOnce("POST /api/auth/sign-in/", 429);
  const user = setup();
  render(<App />);

  await signInWith(user, "aryi@shop.example", "pearls-forever");

  expect((await screen.findByRole("alert")).textContent).toBe(
    "Too many tries. Wait a minute, then try again.",
  );
});

test("an invite that runs out before Start says so", async () => {
  const backend = fakeBackend();
  backend.invite("tok-123", "hilla@shop.example");
  backend.answerOnce("POST /api/auth/invites/tok-123/", 404);
  window.history.replaceState(null, "", "/invite/tok-123");
  const user = setup();
  render(<App />);

  await user.type(await screen.findByLabelText("Password"), "a-long-password");
  await user.click(screen.getByRole("button", { name: "Start" }));

  expect(
    await screen.findByText("This invite link has expired or was already used. Ask for a new one."),
  ).toBeTruthy();
  expect(screen.queryByRole("button", { name: "Start" })).toBeNull();
});

test("a password under 8 characters is refused before it is sent", async () => {
  const backend = fakeBackend();
  backend.invite("tok-123", "hilla@shop.example");
  window.history.replaceState(null, "", "/invite/tok-123");
  const user = setup();
  render(<App />);

  const box = await screen.findByLabelText("Password");
  // The browser's own length check is left out so the page's own shows.
  box.removeAttribute("minLength");
  await user.type(box, "short");
  await user.click(screen.getByRole("button", { name: "Start" }));

  expect((await screen.findByRole("alert")).textContent).toBe("Use at least 8 characters.");
  expect(backend.requests.some((r) => r.method === "POST")).toBe(false);
});

test("a mangled invite link shows the expired words, not a blank page", async () => {
  fakeBackend();
  window.history.replaceState(null, "", "/invite/abc%E0%A4");
  render(<App />);

  expect(
    await screen.findByText("This invite link has expired or was already used. Ask for a new one."),
  ).toBeTruthy();
});

test("a server that can't be reached shows the sign-in page and says so", async () => {
  const backend = fakeBackend();
  backend.answerOnce("GET /api/auth/me/", "down");
  render(<App />);

  expect((await screen.findByRole("status")).textContent).toBe(
    "Couldn't reach the server. Reload the page to try again.",
  );
  expect(screen.getByRole("button", { name: "Sign in" })).toBeTruthy();
});

test("what waits to be recorded goes before the sign-out: afterwards it can't", async () => {
  const backend = fakeBackend();
  backend.account("aryi@shop.example", "pearls-forever");
  backend.signIn("aryi@shop.example");
  const account = { email: "aryi@shop.example", is_staff: false, records_activity: true };
  backend.answerOnce("GET /api/auth/me/", 200, account);
  const user = setup();
  render(<App />);

  await user.click(await (await shownSidebar()).findByRole("button", { name: "Account options" }));
  const seen = () => backend.requests.filter((r) => r.url === "/api/seen/").length;
  const before = seen();
  await user.click(screen.getByRole("menuitem", { name: "Sign out" }));
  await screen.findByRole("button", { name: "Sign in" });

  const asked = backend.requests.map((r) => r.url);
  const first = asked.slice(0, asked.indexOf("/api/auth/sign-out/"));
  expect(first.filter((url) => url === "/api/seen/").length).toBeGreaterThan(before);
});

test("a failed sign-out says so, and a second try that works clears it", async () => {
  const backend = fakeBackend();
  backend.account("aryi@shop.example", "pearls-forever");
  backend.signIn("aryi@shop.example");
  backend.answerOnce("POST /api/auth/sign-out/", "down");
  const user = setup();
  render(<App />);

  await user.click(await (await shownSidebar()).findByRole("button", { name: "Account options" }));
  await user.click(screen.getByRole("menuitem", { name: "Sign out" }));
  expect((await screen.findByRole("alert")).textContent).toBe("Couldn't sign out. Try again.");

  await user.click(sidebar().getByRole("button", { name: "Account options" }));
  await user.click(screen.getByRole("menuitem", { name: "Sign out" }));
  expect(await screen.findByRole("button", { name: "Sign in" })).toBeTruthy();
  expect(screen.queryByText("Couldn't sign out. Try again.")).toBeNull();
});

test("signing in before confirming says so, with Send again", async () => {
  const backend = fakeBackend();
  backend.account("hilla@shop.example", "a long password", false, false);
  const user = setup();
  render(<App />);

  await signInWith(user, "Hilla@shop.example", "a long password");

  expect((await screen.findByRole("alert")).textContent).toBe(
    "Confirm your email first. We sent a link to hilla@shop.example.",
  );
  expect(screen.queryByRole("navigation", { name: "Chats" })).toBeNull();
  await user.click(screen.getByRole("button", { name: "Send again" }));
  expect(await screen.findByText("Sent. It can take a minute to arrive.")).toBeTruthy();
  expect(backend.mailed).toEqual([
    { kind: "confirm", to: "hilla@shop.example" },
    { kind: "confirm", to: "hilla@shop.example" },
  ]);
});

test("the emailed confirm link signs the person in and opens the app", async () => {
  const backend = fakeBackend();
  backend.account("hilla@shop.example", "a long password", false, false);
  backend.session("Pearl studs", "hilla@shop.example");
  backend.confirmLink("tok-confirm", "hilla@shop.example");
  window.history.replaceState(null, "", "/confirm/tok-confirm");
  // Opened straight from the email: no CSRF cookie yet.
  document.cookie = "csrftoken=; expires=Thu, 01 Jan 1970 00:00:00 GMT; path=/";
  render(<App />);

  expect(await (await shownSidebar()).findByRole("button", { name: "Pearl studs" })).toBeTruthy();
  expect(window.location.pathname).toBe("/");
  const confirms = backend.requests.filter((r) => r.url === "/api/auth/confirm/tok-confirm/");
  expect(confirms).toHaveLength(1);
  expect(confirms[0].headers["X-CSRFToken"]).toBe(CSRF);
});

test("an old confirm link says to sign in for a new one", async () => {
  fakeBackend();
  window.history.replaceState(null, "", "/confirm/old");
  render(<App />);

  expect(await screen.findByText("This link has expired. Sign in to get a new one.")).toBeTruthy();
  expect(screen.getByRole("link", { name: "Sign in" }).getAttribute("href")).toBe("/");
});

test("forgot password mails a reset link and says so either way", async () => {
  const backend = fakeBackend();
  backend.account("aryi@shop.example", "pearls-forever");
  const user = setup();
  render(<App />);

  await user.type(await screen.findByLabelText("Email"), "aryi@shop.example");
  await user.click(screen.getByRole("button", { name: "Forgot your password?" }));
  const email = screen.getByLabelText("Email") as HTMLInputElement;
  expect(email.value).toBe("aryi@shop.example");
  await user.click(screen.getByRole("button", { name: "Send reset link" }));

  expect(
    await screen.findByText("If that email has an account, we sent a reset link."),
  ).toBeTruthy();
  expect(backend.mailed).toEqual([{ kind: "reset", to: "aryi@shop.example" }]);
  await user.click(screen.getByRole("button", { name: "Back to sign in" }));
  expect(screen.getByRole("button", { name: "Sign in" })).toBeTruthy();
});

test("a mail that couldn't be sent shows the server's words", async () => {
  const backend = fakeBackend();
  backend.answerOnce("POST /api/auth/password-reset/", 503);
  const user = setup();
  render(<App />);

  await user.click(await screen.findByRole("button", { name: "Forgot your password?" }));
  await user.type(screen.getByLabelText("Email"), "aryi@shop.example");
  await user.click(screen.getByRole("button", { name: "Send reset link" }));
  expect((await screen.findByRole("alert")).textContent).toBe("Forced.");
});

test("the emailed reset link sets a new password and opens the app", async () => {
  const backend = fakeBackend();
  backend.account("aryi@shop.example", "old-password");
  backend.resetLink("MQ/tok-reset", "aryi@shop.example");
  window.history.replaceState(null, "", "/reset/MQ/tok-reset");
  const user = setup();
  render(<App />);

  expect(await screen.findByText("Choose a new password for aryi@shop.example.")).toBeTruthy();
  const password = screen.getByLabelText("Password") as HTMLInputElement;
  expect(password.autocomplete).toBe("new-password");
  await user.type(password, "short");
  await user.click(screen.getByRole("button", { name: "Save" }));
  expect((await screen.findByRole("alert")).textContent).toBe("Use at least 8 characters.");

  await user.clear(password);
  await user.type(password, "a brand new password");
  await user.click(screen.getByRole("button", { name: "Save" }));
  expect(await screen.findByRole("navigation", { name: "Chats" })).toBeTruthy();
  expect(window.location.pathname).toBe("/");
  expect(backend.passwordOf("aryi@shop.example")).toBe("a brand new password");
});

test("a used or old reset link says to ask for a new one", async () => {
  fakeBackend();
  window.history.replaceState(null, "", "/reset/MQ/used");
  render(<App />);

  expect(await screen.findByText("This link has expired. Ask for a new one.")).toBeTruthy();
  expect(screen.queryByRole("button", { name: "Save" })).toBeNull();
});

test("a sign-in whose confirm email couldn't go still offers Send again", async () => {
  const backend = fakeBackend();
  backend.account("hilla@shop.example", "a long password", false, false);
  const couldNot = "Couldn't send the email. Try again in a minute.";
  backend.answerOnce("POST /api/auth/sign-in/", 503, { detail: couldNot, confirm: true });
  const user = setup();
  render(<App />);

  await signInWith(user, "hilla@shop.example", "a long password");
  expect((await screen.findByRole("alert")).textContent).toBe(couldNot);
  expect(screen.getByRole("button", { name: "Send again" })).toBeTruthy();
});

test("a sign-in refused for another reason doesn't ask to confirm", async () => {
  const backend = fakeBackend();
  backend.account("aryi@shop.example", "pearls-forever");
  backend.answerOnce("POST /api/auth/sign-in/", 403);
  const user = setup();
  render(<App />);

  await signInWith(user, "aryi@shop.example", "pearls-forever");
  expect((await screen.findByRole("alert")).textContent).toBe("Forced.");
  expect(screen.queryByRole("button", { name: "Send again" })).toBeNull();
});

const ARYI: Person = {
  id: 4,
  email: "aryi@shop.example",
  shop: "Aryi Pearls",
  joined_at: "2026-09-18T10:00:00Z",
  ads_started: 3,
  ads_left: 0,
  free_ads: 3,
  free_used: 3,
  spent_usd: "21.40",
  ceiling_usd: "60.00",
  paused: false,
  asked_at: "2026-09-20T08:00:00Z",
};

const HILLA: Person = {
  ...ARYI,
  id: 5,
  email: "hilla@shop.example",
  shop: "",
  ads_started: 1,
  ads_left: 2,
  spent_usd: "6.10",
  asked_at: null,
};

test("staff open People, see who asked, and add 1 free ad to an account", async () => {
  const backend = fakeBackend();
  backend.account("julian@adforge.example", "staff-password", true);
  backend.person({ ...ARYI });
  backend.person({ ...HILLA });
  backend.signIn("julian@adforge.example");
  const user = setup();
  render(<App />);

  await user.click((await shownSidebar()).getByRole("button", { name: "Account options" }));
  await user.click(screen.getByRole("menuitem", { name: "Free ads and cards" }));
  const dialog = within(await screen.findByRole("dialog", { name: "Free ads and cards" }));

  const aryi = within(await dialog.findByRole("listitem", { name: "aryi@shop.example" }));
  expect(aryi.getByText("Asked 2 h ago")).toBeTruthy();
  expect(aryi.getByText("Ads: 3 started · 0 left")).toBeTruthy();
  expect(aryi.getByText("Cost so far $21.40 · pauses at $60.00")).toBeTruthy();
  const hilla = within(dialog.getByRole("listitem", { name: "hilla@shop.example" }));
  expect(hilla.queryByText(/Asked/)).toBeNull();
  expect(dialog.getAllByRole("listitem").map((row) => row.getAttribute("aria-label"))).toEqual([
    "aryi@shop.example",
    "hilla@shop.example",
  ]);

  expect(aryi.getByText("3 free ads · 3 used")).toBeTruthy();
  // Lower than the free ads it started would change nothing.
  expect(aryi.getByRole("button", { name: "One fewer free ad" })).toHaveProperty("disabled", true);

  await user.click(aryi.getByRole("button", { name: "One more free ad" }));

  expect(await aryi.findByText("Ads: 3 started · 1 left")).toBeTruthy();
  expect(aryi.getByText("4 free ads · 3 used")).toBeTruthy();
  expect(aryi.queryByText(/Asked/)).toBeNull();
  expect(aryi.getByText("Cost so far $21.40 · pauses at $80.00")).toBeTruthy();
  expect(
    backend.requests.some((r) => r.method === "POST" && r.url === "/api/auth/people/4/free-ads/"),
  ).toBe(true);

  await user.click(aryi.getByRole("button", { name: "One fewer free ad" }));

  expect(await aryi.findByText("3 free ads · 3 used")).toBeTruthy();
  expect(aryi.getByText("Cost so far $21.40 · pauses at $60.00")).toBeTruthy();
});

test("staff give one shop its own price on People, and take it back", async () => {
  const backend = fakeBackend();
  backend.account("julian@adforge.example", "staff-password", true);
  const prices = { price: 20, own_price: null, normal_price: 20 };
  backend.person({ ...ARYI, ...prices });
  backend.person({ ...HILLA, ...prices });
  backend.signIn("julian@adforge.example");
  window.history.replaceState(null, "", "/people");
  const user = setup();
  render(<App />);
  const dialog = within(await screen.findByRole("dialog", { name: "Free ads and cards" }));
  const aryi = within(await dialog.findByRole("listitem", { name: "aryi@shop.example" }));
  expect(aryi.getByText("Price $20")).toBeTruthy();

  await user.click(aryi.getByRole("button", { name: "Change price" }));
  expect(aryi.queryByRole("button", { name: "Back to $20" })).toBeNull();
  const box = aryi.getByLabelText("Price for this shop ($)");
  await user.clear(box);
  expect(aryi.getByRole("button", { name: "Save" })).toHaveProperty("disabled", true);
  await user.type(box, "10{Enter}");

  expect(await aryi.findByText("Price $10 · only for this shop")).toBeTruthy();
  const hilla = within(dialog.getByRole("listitem", { name: "hilla@shop.example" }));
  expect(hilla.getByText("Price $20")).toBeTruthy();

  await user.click(aryi.getByRole("button", { name: "Change price" }));
  await user.click(aryi.getByRole("button", { name: "Back to $20" }));
  expect(await aryi.findByText("Price $20")).toBeTruthy();
});

test("an account is found by its shop's name, says when it is paused, and leads to its activity", async () => {
  const backend = fakeBackend();
  backend.account("julian@adforge.example", "staff-password", true);
  backend.person({ ...ARYI, paused: true });
  backend.person({ ...HILLA });
  backend.signIn("julian@adforge.example");
  window.history.replaceState(null, "", "/people");
  const user = setup();
  render(<App />);
  const dialog = within(await screen.findByRole("dialog", { name: "Free ads and cards" }));
  expect(await dialog.findByText("Paused at $60.00 · cost so far $21.40")).toBeTruthy();

  const box = dialog.getByRole("searchbox", { name: "Search a shop or email" });
  await user.type(box, "nobody");
  expect(dialog.getByText("No shop fits.")).toBeTruthy();
  await user.clear(box);
  await user.type(box, "PEARLS");
  expect(dialog.getAllByRole("listitem")).toHaveLength(1);

  await user.click(dialog.getByRole("button", { name: "Their activity" }));
  expect(screen.queryByRole("dialog", { name: "Free ads and cards" })).toBeNull();
  expect(await screen.findByRole("dialog", { name: "Activity" })).toBeTruthy();
});

test("the People link in an ask email opens People for staff", async () => {
  const backend = fakeBackend();
  backend.account("julian@adforge.example", "staff-password", true);
  backend.person({ ...ARYI });
  backend.signIn("julian@adforge.example");
  window.history.replaceState(null, "", "/people");
  render(<App />);

  const dialog = within(await screen.findByRole("dialog", { name: "Free ads and cards" }));
  expect(await dialog.findByRole("listitem", { name: "aryi@shop.example" })).toBeTruthy();
});

test("the chat link in an ask email opens that chat", async () => {
  const backend = fakeBackend();
  backend.account("julian@adforge.example", "staff-password", true);
  backend.session("Aryi's pearls", "aryi@shop.example");
  backend.session("Hilla's ring", "hilla@shop.example");
  backend.signIn("julian@adforge.example");
  window.history.replaceState(null, "", "/chats/session-1");
  render(<App />);

  await waitFor(() => expect(chatTitle()).toBe("Aryi's pearls"));
});

test("the link in an ads-ready email opens the owner's own chat", async () => {
  const backend = fakeBackend();
  backend.account("aryi@shop.example", "password1", false);
  backend.session("Pearl studs", "aryi@shop.example");
  backend.session("Pearl hoops", "aryi@shop.example");
  backend.signIn("aryi@shop.example");
  window.history.replaceState(null, "", "/chats/session-2");
  render(<App />);

  await waitFor(() => expect(chatTitle()).toBe("Pearl hoops"));
});

test("signed out with no password, an older ads-ready email's link opens the video", async () => {
  const backend = fakeBackend();
  backend.answerOnce("POST /api/sessions/session-2/emailed-video/", 200, { code: "abc" });
  backend.answerOnce("GET /api/shared/abc/", 200, {
    video: "/shared/abc/video.mp4",
    download: { state: "none" },
  });
  window.history.replaceState(null, "", "/chats/session-2");
  render(<App />);

  expect(await screen.findByLabelText("Shared video")).toBeTruthy();
  expect(screen.queryByRole("button", { name: "Sign in" })).toBeNull();
});

test("signed out, the link in an ads-ready email opens the chat after signing in", async () => {
  const backend = fakeBackend();
  backend.account("aryi@shop.example", "pearls-forever");
  backend.session("Pearl studs", "aryi@shop.example");
  backend.session("Pearl hoops", "aryi@shop.example");
  window.history.replaceState(null, "", "/chats/session-2");
  const user = setup();
  render(<App />);

  await signInWith(user, "aryi@shop.example", "pearls-forever");

  await waitFor(() => expect(chatTitle()).toBe("Pearl hoops"));
});

test("a shop owner has no People in the menu", async () => {
  const backend = fakeBackend();
  backend.account("aryi@shop.example", "password1", false);
  backend.signIn("aryi@shop.example");
  window.history.replaceState(null, "", "/people");
  const user = setup();
  render(<App />);

  await user.click((await shownSidebar()).getByRole("button", { name: "Account options" }));
  expect(screen.queryByRole("menuitem", { name: "Free ads and cards" })).toBeNull();
  expect(screen.queryByRole("dialog", { name: "Free ads and cards" })).toBeNull();
});

test("a plus that fails says so and leaves the row as it was", async () => {
  const backend = fakeBackend();
  backend.account("julian@adforge.example", "staff-password", true);
  backend.person({ ...ARYI });
  backend.signIn("julian@adforge.example");
  backend.answerOnce("POST /api/auth/people/4/free-ads/", 400, { detail: "No such account." });
  window.history.replaceState(null, "", "/people");
  const user = setup();
  render(<App />);
  const dialog = within(await screen.findByRole("dialog", { name: "Free ads and cards" }));
  const aryi = within(await dialog.findByRole("listitem", { name: "aryi@shop.example" }));

  await user.click(aryi.getByRole("button", { name: "One more free ad" }));

  expect(await dialog.findByRole("alert")).toHaveProperty("textContent", "No such account.");
  expect(aryi.getByText("Asked 2 h ago")).toBeTruthy();
});

test("staff edit the offer, see each box change as they type, and save it", async () => {
  const backend = fakeBackend();
  backend.account("julian@adforge.example", "staff-password", true);
  backend.signIn("julian@adforge.example");
  const user = setup();
  render(<App />);

  await user.click((await shownSidebar()).getByRole("button", { name: "Account options" }));
  await user.click(screen.getByRole("menuitem", { name: "Offer wording" }));
  const page = within(await screen.findByRole("main", { name: "Offer" }));

  const before = within(await page.findByRole("region", { name: "Before launch preview" }));
  expect(before.getByRole("heading", { name: "First 20 shops:" }));
  expect(before.getByText("If $20 is a problem, email me.")).toBeTruthy();
  expect(before.getByText("30 free video ads now")).toBeTruthy();
  expect(before.getByText("Free until the day we launch, in a few weeks.")).toBeTruthy();
  expect(before.getByText("Why so cheap? That is why only 20 shops get this.")).toBeTruthy();
  expect(before.getByText("You are not charged today.")).toBeTruthy();
  expect(before.getByRole("button", { name: "Add your card" })).toBeTruthy();
  expect(before.getByRole("link", { name: "Terms" }).getAttribute("href")).toBe("/terms");
  const after = within(page.getByRole("region", { name: "After launch preview" }));
  expect(after.getByRole("button", { name: "Pay $20" })).toBeTruthy();
  expect(after.getByText("Pay $20 and I work for you.")).toBeTruthy();
  const failed = within(page.getByRole("region", { name: "Failed charge preview" }));
  expect(failed.getByText(/Pay \$20 to keep your 30 ads a month/)).toBeTruthy();

  const price = page.getByRole("spinbutton", { name: "Price ($)" });
  await user.clear(price);
  await user.type(price, "25");
  const button = page.getByRole("textbox", { name: "Button before launch" });
  await user.clear(button);
  await user.type(button, "Save my card");

  const beside = page.getByRole("textbox", { name: "Words beside the button before launch" });
  await user.clear(beside);
  await user.type(beside, "Nothing today.");

  expect(after.getByRole("button", { name: "Pay $25" })).toBeTruthy();
  expect(after.getByText("$25, one time")).toBeTruthy();
  expect(before.getByRole("button", { name: "Save my card" })).toBeTruthy();
  expect(before.getByText("Nothing today.")).toBeTruthy();
  await user.click(page.getByRole("button", { name: "Save" }));

  expect(await page.findByText("Saved")).toBeTruthy();
  expect(backend.offerSaves).toEqual([
    {
      price: 25,
      before_button: "Save my card",
      before_button_note: "Nothing today.",
      terms_version: 1,
    },
  ]);
  expect(page.getByRole("button", { name: "Save" })).toHaveProperty("disabled", true);
});

test("staff turn the preview mark on with the offer's Save", async () => {
  const backend = fakeBackend();
  backend.account("julian@adforge.example", "staff-password", true);
  backend.signIn("julian@adforge.example");
  window.history.replaceState(null, "", "/offer");
  const user = setup();
  render(<App />);
  const page = within(await screen.findByRole("main", { name: "Offer" }));
  const mark = await page.findByRole("switch", {
    name: "Show the preview mark to people with no card",
  });
  expect(mark.getAttribute("aria-checked")).toBe("false");

  await user.click(mark);
  await user.click(page.getByRole("button", { name: "Save" }));

  expect(await page.findByText("Saved")).toBeTruthy();
  expect(mark.getAttribute("aria-checked")).toBe("true");
  expect(backend.offerSaves).toEqual([{ preview_mark: true, terms_version: 1 }]);
});

test("a refused offer save says why and marks the field", async () => {
  const backend = fakeBackend();
  backend.account("julian@adforge.example", "staff-password", true);
  backend.signIn("julian@adforge.example");
  window.history.replaceState(null, "", "/offer");
  const user = setup();
  render(<App />);
  const page = within(await screen.findByRole("main", { name: "Offer" }));
  const button = await page.findByRole("textbox", { name: "Button after launch" });

  await user.clear(button);
  await user.type(button, "Pay {{pirce}");
  await user.click(page.getByRole("button", { name: "Save" }));

  expect((await page.findByRole("alert")).textContent).toContain("{pirce}");
  expect(button.getAttribute("aria-invalid")).toBe("true");
});

test("a shop owner has no Offer in the menu and no Offer page", async () => {
  const backend = fakeBackend();
  backend.account("aryi@shop.example", "password1", false);
  backend.signIn("aryi@shop.example");
  window.history.replaceState(null, "", "/offer");
  const user = setup();
  render(<App />);

  await user.click((await shownSidebar()).getByRole("button", { name: "Account options" }));
  expect(screen.queryByRole("menuitem", { name: "Offer wording" })).toBeNull();
  expect(screen.queryByRole("main", { name: "Offer" })).toBeNull();
});

test("the Terms page opens signed out with its date and sections", async () => {
  fakeBackend();
  window.history.replaceState(null, "", "/terms");
  render(<App />);

  expect(await screen.findByRole("heading", { level: 1, name: "AdForge Terms of Service" }));
  expect(screen.getByText("Last updated December 10, 2026")).toBeTruthy();
  expect(
    screen.getByRole("heading", { level: 2, name: "5. Founding Shop Offer, fees and payment" }),
  );
  expect(screen.getByText("A single payment of $20 on Launch Day.")).toBeTruthy();
  expect(screen.getByText("AdForge", { selector: "strong" })).toBeTruthy();
  expect(screen.queryByRole("textbox", { name: /email/i })).toBeNull();
});

test("staff see each account's card and the totals, and remove a card after one confirm", async () => {
  const backend = fakeBackend();
  backend.account("julian@adforge.example", "staff-password", true);
  const card = { brand: "visa", last4: "4242", at: "2026-12-10T10:00:00Z", reason: "" };
  backend.person({ ...ARYI, card: { ...card, state: "on_file" } });
  backend.person({ ...HILLA, card: { ...card, state: "failed", reason: "Card declined." } });
  backend.person({
    ...HILLA,
    id: 6,
    email: "eddie@shop.example",
    card: { ...card, state: "paid" },
  });
  backend.person({ ...HILLA, id: 7, email: "jerome@shop.example", card: null });
  backend.cardTotals({ on_file: 1, spots: 20, taken: 3, paid: 1, failed: 1, paid_usd: 20 });
  backend.signIn("julian@adforge.example");
  window.history.replaceState(null, "", "/people");
  const user = setup();
  render(<App />);
  const dialog = within(await screen.findByRole("dialog", { name: "Free ads and cards" }));

  expect(
    await dialog.findByText("1 card on file · 3 of 20 spots · 1 paid · 1 failed · $20 paid in"),
  ).toBeTruthy();
  const aryi = within(await dialog.findByRole("listitem", { name: "aryi@shop.example" }));
  expect(aryi.getByText("Card on file · Visa 4242 · Dec 10")).toBeTruthy();
  const hilla = within(dialog.getByRole("listitem", { name: "hilla@shop.example" }));
  expect(hilla.getByText("Payment failed · Card declined.")).toBeTruthy();
  expect(hilla.getByRole("button", { name: "Remove card" })).toBeTruthy();
  const eddie = within(dialog.getByRole("listitem", { name: "eddie@shop.example" }));
  expect(eddie.getByText("Paid · Visa 4242 · Dec 10")).toBeTruthy();
  expect(eddie.queryByRole("button", { name: "Remove card" })).toBeNull();
  const jerome = within(dialog.getByRole("listitem", { name: "jerome@shop.example" }));
  expect(jerome.queryByText(/Card/)).toBeNull();

  await user.click(aryi.getByRole("button", { name: "Remove card" }));
  expect(aryi.getByText("Remove this card? It won't be charged.")).toBeTruthy();
  expect(backend.requests.some((r) => r.url.endsWith("/remove-card/"))).toBe(false);
  await user.click(aryi.getByRole("button", { name: "Remove" }));

  expect(await aryi.findByText("Card removed")).toBeTruthy();
  expect(aryi.queryByRole("button", { name: "Remove card" })).toBeNull();
  expect(
    backend.requests.some(
      (r) => r.method === "POST" && r.url === "/api/auth/people/4/remove-card/",
    ),
  ).toBe(true);
  expect(
    await dialog.findByText("0 cards on file · 2 of 20 spots · 1 paid · 1 failed · $20 paid in"),
  ).toBeTruthy();
});

test("Keep leaves the card on file", async () => {
  const backend = fakeBackend();
  backend.account("julian@adforge.example", "staff-password", true);
  backend.person({
    ...ARYI,
    card: { state: "on_file", brand: "visa", last4: "4242", at: NOW, reason: "" },
  });
  backend.signIn("julian@adforge.example");
  window.history.replaceState(null, "", "/people");
  const user = setup();
  render(<App />);
  const dialog = within(await screen.findByRole("dialog", { name: "Free ads and cards" }));
  const aryi = within(await dialog.findByRole("listitem", { name: "aryi@shop.example" }));

  await user.click(aryi.getByRole("button", { name: "Remove card" }));
  await user.click(aryi.getByRole("button", { name: "Keep" }));

  expect(aryi.getByRole("button", { name: "Remove card" })).toBeTruthy();
  expect(backend.requests.some((r) => r.url.endsWith("/remove-card/"))).toBe(false);
});

test("back from Stripe's card page the chat it came from checks for the card", async () => {
  const backend = fakeBackend();
  backend.account("aryi@shop.example", "password1", false);
  backend.session("Aryi's pearls", "aryi@shop.example");
  backend.signIn("aryi@shop.example");
  window.history.replaceState(null, "", "/chats/session-1?card=saved");
  render(<App />);

  expect(
    await screen.findByText(
      "Your card is saved. You have unlimited video ads, free until launch day.",
    ),
  ).toBeTruthy();
  expect(backend.requests.some((r) => r.url === "/api/auth/card/check/")).toBe(true);
  expect(window.location.pathname).toBe("/");
});

test("back from Stripe's pay page the chat it came from checks for the payment", async () => {
  const backend = fakeBackend();
  backend.account("aryi@shop.example", "password1", false);
  backend.session("Aryi's pearls", "aryi@shop.example");
  backend.signIn("aryi@shop.example");
  window.history.replaceState(null, "", "/chats/session-1?card=paid");
  render(<App />);

  await waitFor(() =>
    expect(backend.requests.some((r) => r.url === "/api/auth/card/check/")).toBe(true),
  );
  expect(window.location.pathname).toBe("/");
});

test("a removal Stripe didn't answer still removes the card and says so", async () => {
  const backend = fakeBackend();
  backend.account("julian@adforge.example", "staff-password", true);
  backend.person({
    ...ARYI,
    card: { state: "on_file", brand: "visa", last4: "4242", at: NOW, reason: "" },
  });
  backend.stripeIsDown();
  backend.signIn("julian@adforge.example");
  window.history.replaceState(null, "", "/people");
  const user = setup();
  render(<App />);
  const dialog = within(await screen.findByRole("dialog", { name: "Free ads and cards" }));
  const aryi = within(await dialog.findByRole("listitem", { name: "aryi@shop.example" }));

  await user.click(aryi.getByRole("button", { name: "Remove card" }));
  await user.click(aryi.getByRole("button", { name: "Remove" }));

  expect(await aryi.findByText("Card removed")).toBeTruthy();
  expect(
    aryi.getByText("Removed here, so it will never be charged. Stripe didn't answer."),
  ).toBeTruthy();
});

test("staff charge the cards after a confirm that names the cards and the total", async () => {
  vi.useFakeTimers({ toFake: ["setInterval", "clearInterval"], shouldAdvanceTime: true });
  try {
    const backend = fakeBackend();
    backend.account("julian@adforge.example", "staff-password", true);
    const card = { brand: "visa", last4: "4242", at: NOW, reason: "" };
    const aryi: Person = { ...ARYI, card: { ...card, state: "on_file" } };
    const hilla: Person = { ...HILLA, card: { ...card, state: "on_file" } };
    backend.person(aryi);
    backend.person(hilla);
    backend.cardTotals({ on_file: 2, spots: 20, taken: 2, paid: 0, failed: 0, paid_usd: 0 });
    backend.charges({ cards: 2, total_usd: 40 }, () => {
      aryi.card = { ...card, state: "paid" };
      hilla.card = { ...card, state: "failed", reason: "Your card was declined." };
      backend.cardTotals({ on_file: 0, spots: 20, taken: 2, paid: 1, failed: 1, paid_usd: 20 });
    });
    backend.signIn("julian@adforge.example");
    window.history.replaceState(null, "", "/people");
    const user = setup();
    render(<App />);
    const dialog = within(await screen.findByRole("dialog", { name: "Free ads and cards" }));

    await user.click(await dialog.findByRole("button", { name: "Charge the cards" }));

    expect(dialog.getByText("Charge 2 cards, $40 in all? Each is charged once, now.")).toBeTruthy();
    expect(backend.requests.some((r) => r.method === "POST" && r.url.endsWith("/charge/"))).toBe(
      false,
    );
    await user.click(dialog.getByRole("button", { name: "Charge" }));

    const going = await dialog.findByRole("button", { name: "Charging the cards..." });
    expect((going as HTMLButtonElement).disabled).toBe(true);
    await act(() => vi.advanceTimersByTimeAsync(3000));
    await act(() => vi.advanceTimersByTimeAsync(3000));

    const aryiRow = within(await dialog.findByRole("listitem", { name: "aryi@shop.example" }));
    expect(await aryiRow.findByText(/^Paid ·/)).toBeTruthy();
    const hillaRow = within(dialog.getByRole("listitem", { name: "hilla@shop.example" }));
    expect(hillaRow.getByText("Payment failed · Your card was declined.")).toBeTruthy();
    expect(
      dialog.getByText("0 cards on file · 2 of 20 spots · 1 paid · 1 failed · $20 paid in"),
    ).toBeTruthy();
    expect(
      (dialog.getByRole("button", { name: "No cards to charge" }) as HTMLButtonElement).disabled,
    ).toBe(true);
    expect(
      backend.requests.filter((r) => r.method === "POST" && r.url.endsWith("/charge/")),
    ).toHaveLength(1);
  } finally {
    vi.useRealTimers();
  }
});

test("staff charge one shop its own price after one confirm", async () => {
  const backend = fakeBackend();
  backend.account("julian@adforge.example", "staff-password", true);
  const card = { state: "on_file" as const, brand: "visa", last4: "4242", at: NOW, reason: "" };
  const aryi: Person = { ...ARYI, shop: "Aryi's pearls", price: 20, normal_price: 20, card };
  backend.person(aryi);
  backend.person({ ...HILLA, price: 20, card });
  backend.cardTotals({ on_file: 2, spots: 20, taken: 2, paid: 0, failed: 0, paid_usd: 0 });
  backend.charges({ cards: 2, total_usd: 40 }, () => {});
  backend.signIn("julian@adforge.example");
  window.history.replaceState(null, "", "/people");
  const user = setup();
  render(<App />);
  const dialog = within(await screen.findByRole("dialog", { name: "Free ads and cards" }));
  const row = within(await dialog.findByRole("listitem", { name: "aryi@shop.example" }));
  const charged = () => backend.requests.some((r) => r.url.endsWith("/charge-card/"));

  // The price changed in another tab since: the confirm names the new one.
  const before = await row.findByRole("button", { name: "Charge $20" });
  aryi.price = 12;
  await user.click(before);
  expect(await row.findByText("Charge Aryi's pearls $12 now?")).toBeTruthy();
  await user.click(row.getByRole("button", { name: "Cancel" }));
  expect(charged()).toBe(false);
  // And changed once more while the confirm was open: the server charges nothing.
  await user.click(row.getByRole("button", { name: "Charge $12" }));
  const confirm = await row.findByRole("button", { name: "Charge" });
  aryi.price = 15;
  await user.click(confirm);
  expect(await row.findByText("Its price changed.")).toBeTruthy();
  aryi.price = 12;
  await user.click(row.getByRole("button", { name: "Charge $15" }));
  await user.click(await row.findByRole("button", { name: "Charge" }));

  expect(await row.findByText(/^Paid \$12 · Visa 4242 ·/)).toBeTruthy();
  expect(row.queryByRole("button", { name: /^Charge/ })).toBeNull();
  expect(
    await dialog.findByText("1 card on file · 2 of 20 spots · 1 paid · 0 failed · $12 paid in"),
  ).toBeTruthy();
  const hilla = within(dialog.getByRole("listitem", { name: "hilla@shop.example" }));
  expect(hilla.getByRole("button", { name: "Charge $20" })).toBeTruthy();
});

test("a charge Stripe never got leaves the card on file with a note", async () => {
  const backend = fakeBackend();
  backend.account("julian@adforge.example", "staff-password", true);
  const card = { state: "on_file" as const, brand: "visa", last4: "4242", at: NOW, reason: "" };
  backend.person({ ...ARYI, price: 20, card });
  backend.stripeIsDown();
  backend.signIn("julian@adforge.example");
  window.history.replaceState(null, "", "/people");
  const user = setup();
  render(<App />);
  const row = within(await screen.findByRole("listitem", { name: "aryi@shop.example" }));

  await user.click(row.getByRole("button", { name: "Charge $20" }));
  await user.click(await row.findByRole("button", { name: "Charge" }));

  expect(await row.findByText("Press Charge again.")).toBeTruthy();
  expect(row.getByRole("button", { name: "Charge $20" })).toBeTruthy();
});

test("Cancel on the confirm charges nothing", async () => {
  const backend = fakeBackend();
  backend.account("julian@adforge.example", "staff-password", true);
  backend.person({
    ...ARYI,
    card: { state: "on_file", brand: "visa", last4: "4242", at: NOW, reason: "" },
  });
  backend.charges({ cards: 1, total_usd: 20 }, () => {});
  backend.signIn("julian@adforge.example");
  window.history.replaceState(null, "", "/people");
  const user = setup();
  render(<App />);
  const dialog = within(await screen.findByRole("dialog", { name: "Free ads and cards" }));

  await user.click(await dialog.findByRole("button", { name: "Charge the cards" }));
  expect(dialog.getByText("Charge 1 card, $20 in all? Each is charged once, now.")).toBeTruthy();
  await user.click(dialog.getByRole("button", { name: "Cancel" }));

  expect(dialog.getByRole("button", { name: "Charge the cards" })).toBeTruthy();
  expect(backend.requests.some((r) => r.method === "POST" && r.url.endsWith("/charge/"))).toBe(
    false,
  );
});

test("People has no Charge the cards while the offer is off", async () => {
  const backend = fakeBackend();
  backend.account("julian@adforge.example", "staff-password", true);
  backend.person(ARYI);
  backend.signIn("julian@adforge.example");
  window.history.replaceState(null, "", "/people");
  render(<App />);
  const dialog = within(await screen.findByRole("dialog", { name: "Free ads and cards" }));

  await dialog.findByRole("listitem", { name: "aryi@shop.example" });
  await waitFor(() =>
    expect(backend.requests.some((r) => r.url === "/api/auth/people/charge/")).toBe(true),
  );
  expect(dialog.queryByRole("button", { name: /charge/i })).toBeNull();
});

// The app reloads itself for a new version (issue #2077), and the chat that was open is open again.

/** Has the open tab reload itself for the next version, then loads the page as that reload
 * does: what the page held is gone and the tab's session storage is kept. */
async function updateAndReload(backend: ReturnType<typeof fakeBackend>) {
  await updateServed(backend);
  loadAgain();
}

async function updateServed(backend: ReturnType<typeof fakeBackend>) {
  backend.answerOnce("GET /version.json", 200, { version: "next" });
  document.dispatchEvent(new Event("visibilitychange"));
  await screen.findByText("A new version is ready.");
}

/** The update, held back by typed words, goes ahead. */
async function updateGoesAhead() {
  await waitFor(() => expect(sessionStorage.getItem("adforge.reloadedFor")).toBe("next"));
  loadAgain();
}

function loadAgain() {
  cleanup();
  render(<App />);
}

/** The app of a shop with two chats, or of staff, with the chat "Pearl studs" open. */
async function withAChatOpen(email = "aryi@shop.example") {
  vi.stubEnv("PROD", true);
  const backend = fakeBackend();
  backend.account("aryi@shop.example", "pearls-forever");
  backend.account("julian@adforge.example", "staff-password", true);
  backend.session("Pearl studs", "aryi@shop.example");
  backend.session("Pearl hoops", "aryi@shop.example");
  backend.signIn(email);
  const user = setup();
  render(<App />);
  await user.click(await (await shownSidebar()).findByRole("button", { name: /Pearl studs/ }));
  return { backend, user };
}

test("a shop's open chat is open again after the app updates itself", async () => {
  const { backend } = await withAChatOpen();

  await updateAndReload(backend);

  await waitFor(() => expect(chatTitle()).toBe("Pearl studs"));
  expect(window.location.pathname).toBe("/");
});

test("the chat is opened again once: the next load of the tab opens as usual", async () => {
  const { backend } = await withAChatOpen("julian@adforge.example");
  await updateAndReload(backend);
  await waitFor(() => expect(chatTitle()).toBe("Pearl studs"));

  loadAgain();

  await (await shownSidebar()).findByRole("button", { name: /Pearl studs/ });
  expect(chatTitle()).toBe("New chat");
});

test("someone else signing in after the update starts on a new chat", async () => {
  const { backend, user } = await withAChatOpen();
  backend.endSession();
  await updateAndReload(backend);

  // Staff may open every chat, so only the rule keeps this one closed.
  await signInWith(user, "julian@adforge.example", "staff-password");

  await (await shownSidebar()).findByRole("button", { name: /Pearl studs/ });
  expect(chatTitle()).toBe("New chat");
});

test("the same person signing in after the update is back in their chat", async () => {
  const { backend, user } = await withAChatOpen();
  backend.endSession();
  await updateAndReload(backend);

  await signInWith(user, "aryi@shop.example", "pearls-forever");

  await waitFor(() => expect(chatTitle()).toBe("Pearl studs"));
});

test("a chat gone since the update leaves the app on a new chat", async () => {
  const { backend } = await withAChatOpen();
  backend.forget("Pearl studs");

  await updateAndReload(backend);

  await (await shownSidebar()).findByRole("button", { name: "Pearl hoops" });
  const requests = backend.requests.length;
  await vi.advanceTimersByTimeAsync(10_000);
  const since = backend.requests.slice(requests).map((one) => one.url);
  expect(since.filter((url) => url.startsWith("/api/sessions/session-1/"))).toEqual([]);
  expect(chatTitle()).toBe("New chat");
});

test("a chat's link opened in the tab after the update wins over the chat left open", async () => {
  const { backend } = await withAChatOpen();
  window.history.replaceState(null, "", "/chats/session-2");

  await updateAndReload(backend);

  await waitFor(() => expect(chatTitle()).toBe("Pearl hoops"));
});

test("after an update with no chat open, the app opens on a new chat", async () => {
  const { backend, user } = await withAChatOpen();
  await user.click(screen.getByRole("button", { name: "New chat" }));

  await updateAndReload(backend);

  await (await shownSidebar()).findByRole("button", { name: "Pearl studs" });
  expect(chatTitle()).toBe("New chat");
});

test("a refresh by hand opens on a new chat, not the chat that was open", async () => {
  await withAChatOpen();

  loadAgain();

  await (await shownSidebar()).findByRole("button", { name: "Pearl studs" });
  expect(chatTitle()).toBe("New chat");
});

test("the first message of a new chat, sent with an update waiting, comes back in that chat", async () => {
  const { backend, user } = await withAChatOpen();
  await user.click(screen.getByRole("button", { name: "New chat" }));
  const usual = globalThis.fetch;
  vi.stubGlobal("fetch", async (url: string, init?: RequestInit) => {
    if (init?.method !== "POST" || !url.startsWith("/api/sessions/")) return usual(url, init);
    const session = { id: "session-3", name: "My ring", created_at: NOW };
    if (url === "/api/sessions/") {
      backend.session("My ring", "aryi@shop.example");
      return Response.json(session);
    }
    const message = { seq: 1, role: "user", text: "My ring", created_at: NOW, attachments: [] };
    return Response.json({ session, message });
  });
  await user.type(screen.getByLabelText("Message"), "My ring");
  await updateServed(backend);
  await user.keyboard("{Enter}");
  await updateGoesAhead();

  await waitFor(() => expect(chatTitle()).toBe("My ring"));
});

test("leaving a draft for another chat, with an update waiting, comes back in the other chat", async () => {
  const { backend, user } = await withAChatOpen();
  await user.type(screen.getByLabelText("Message"), "Make them sparkle");
  await updateServed(backend);
  await user.click(sidebar().getByRole("button", { name: "Pearl hoops" }));
  await updateGoesAhead();

  await waitFor(() => expect(chatTitle()).toBe("Pearl hoops"));
});
