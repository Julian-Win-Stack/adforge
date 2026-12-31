import { cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { PayPage } from "./PayPage";
import { PeopleDialog } from "./People";
import type { ShopOffer } from "./api";

const BOX: ShopOffer = {
  kind: "card",
  founder_note: "Hi, I'm Julian.",
  video: null,
  lines: ["First 20 shops:", "30 free video ads now | Free until the day we launch."],
  note: "",
  button: "Add your card",
  button_note: "You are not charged today.",
  small_print: "By adding your card you agree to the {terms}.",
  terms_url: "/terms",
};

type Call = { method: string; url: string; body: unknown };
let calls: Call[] = [];
let answers: Record<string, () => Response> = {};
const assign = vi.fn();
const replace = vi.fn();

function openAt(path: string) {
  window.history.replaceState(null, "", path);
  vi.stubGlobal("location", {
    origin: window.location.origin,
    pathname: window.location.pathname,
    search: window.location.search,
    assign,
    replace,
  });
}

beforeEach(() => {
  calls = [];
  answers = {};
  document.cookie = "csrftoken=token";
  vi.stubGlobal("fetch", async (url: string, init?: RequestInit) => {
    const method = (init?.method ?? "GET").toUpperCase();
    calls.push({ method, url, body: init?.body ? JSON.parse(String(init.body)) : null });
    const answer = answers[`${method} ${url}`];
    return answer ? answer() : new Response("{}", { status: 404 });
  });
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  assign.mockClear();
  replace.mockClear();
});

test("signed out, the email box sits above the button and the button opens Stripe", async () => {
  openAt("/pay?email=shop%40shop.test");
  answers["GET /api/auth/pay-link/?email=shop%40shop.test"] = () =>
    Response.json({ open: true, account: null, box: BOX });
  answers["POST /api/auth/pay-link/"] = () =>
    Response.json({ url: "https://stripe.test/cs_1" }, { status: 201 });
  render(<PayPage />);

  const email = await screen.findByLabelText("Your email");
  expect((email as HTMLInputElement).value).toBe("shop@shop.test");
  const box = screen.getByText("First 20 shops:").closest(".offer-box") as HTMLElement;
  expect(within(box).getByText("Hi, I'm Julian.")).toBeTruthy();
  expect(within(box).getByLabelText("Your email")).toBe(email);
  await userEvent.click(screen.getByRole("button", { name: "Add your card" }));

  await waitFor(() => expect(assign).toHaveBeenCalledWith("https://stripe.test/cs_1"));
  expect(calls.at(-1)?.body).toEqual({
    email: "shop@shop.test",
    viewer: expect.any(String),
  });
});

test("signed in with no email in the link, the page names the account and has no email box", async () => {
  openAt("/pay");
  answers["GET /api/auth/pay-link/"] = () =>
    Response.json({ open: true, account: "me@shop.test", box: BOX });
  answers["POST /api/auth/pay-link/"] = () =>
    Response.json({ url: null, detail: "A card is already saved for this email." });
  render(<PayPage />);

  expect(await screen.findByText("For your account me@shop.test")).toBeTruthy();
  expect(screen.queryByLabelText("Your email")).toBeNull();
  await userEvent.click(screen.getByRole("button", { name: "Add your card" }));
  expect(await screen.findByText("A card is already saved for this email.")).toBeTruthy();
  expect(assign).not.toHaveBeenCalled();
});

test("while paying isn't open the page says so", async () => {
  openAt("/pay");
  answers["GET /api/auth/pay-link/"] = () => Response.json({}, { status: 404 });
  render(<PayPage />);
  expect(await screen.findByText("Paying isn't open right now.")).toBeTruthy();
});

test("back from Stripe with no account, a password makes the account and opens the app", async () => {
  openAt("/pay?done=tok");
  answers["GET /api/auth/pay-link/done/tok/"] = () =>
    Response.json({ state: "make_account", email: "new@shop.test", line: "Your card is saved." });
  answers["POST /api/auth/pay-link/done/tok/"] = () =>
    Response.json({ email: "new@shop.test" }, { status: 201 });
  render(<PayPage />);

  expect(await screen.findByText("Your card is saved.")).toBeTruthy();
  expect((screen.getByLabelText("Email") as HTMLInputElement).value).toBe("new@shop.test");
  expect(screen.getByLabelText("Email").hasAttribute("readonly")).toBe(true);
  await userEvent.type(screen.getByLabelText("Password"), "a long password");
  await userEvent.click(screen.getByRole("button", { name: "Make my account" }));

  await waitFor(() => expect(assign).toHaveBeenCalledWith("/"));
  expect(calls.at(-1)?.body).toEqual({ password: "a long password" });
});

test("back from Stripe with an account, the page offers Open AdForge", async () => {
  openAt("/pay?done=tok");
  answers["GET /api/auth/pay-link/done/tok/"] = () =>
    Response.json({ state: "account", email: "me@shop.test", line: "Your card is saved." });
  render(<PayPage />);
  expect((await screen.findByRole("link", { name: "Open AdForge" })).getAttribute("href")).toBe(
    "/?card=saved",
  );
  expect(screen.queryByLabelText("Password")).toBeNull();
});

test("back from Stripe without finishing, the pay page opens again with the email", async () => {
  openAt("/pay?done=tok");
  answers["GET /api/auth/pay-link/done/tok/"] = () =>
    Response.json({ state: "not_finished", email: "me@shop.test", line: "" });
  render(<PayPage />);
  await waitFor(() => expect(replace).toHaveBeenCalledWith("/pay?email=me%40shop.test"));
});

test("People copies each pay link and lists cards waiting for an account", async () => {
  openAt("/people");
  const writeText = vi.fn(async () => {});
  vi.stubGlobal("navigator", { ...navigator, clipboard: { writeText } });
  answers["GET /api/auth/people/"] = () =>
    Response.json([
      {
        id: 1,
        shop: "",
        email: "shop@shop.test",
        joined_at: "2026-12-01T00:00:00Z",
        ads_started: 0,
        ads_left: 3,
        added: 0,
        spent_usd: "0.00",
        ceiling_usd: "60.00",
        paused: false,
        asked_at: null,
      },
    ]);
  answers["GET /api/auth/people/waiting/"] = () =>
    Response.json([
      {
        email: "new@shop.test",
        price: 20,
        card: {
          state: "on_file",
          brand: "visa",
          last4: "4242",
          at: "2026-12-21T00:00:00Z",
          reason: "",
        },
      },
    ]);
  answers["GET /api/auth/people/charge/"] = () =>
    Response.json({ cards: 1, total_usd: 20, running: false, launched_at: null });
  answers["POST /api/auth/people/waiting/remove/"] = () => Response.json({ waiting: [] });
  render(<PeopleDialog onClose={() => {}} onActivity={() => {}} />);

  const waiting = await screen.findByRole("listitem", { name: "new@shop.test" });
  expect(within(waiting).getByText("No account yet")).toBeTruthy();
  expect(within(waiting).getByText("Card on file · Visa 4242 · Dec 21")).toBeTruthy();
  const shop = await screen.findByRole("listitem", { name: "shop@shop.test" });
  await userEvent.click(within(shop).getByRole("button", { name: "Copy pay link" }));
  expect(writeText).toHaveBeenCalledWith(`${window.location.origin}/pay?email=shop%40shop.test`);
  const top = screen.getByText("Anyone can add their card at the pay link.").parentElement!;
  await userEvent.click(within(top).getByRole("button", { name: "Copy pay link" }));
  expect(writeText).toHaveBeenLastCalledWith(`${window.location.origin}/pay`);

  await userEvent.click(within(waiting).getByRole("button", { name: "Remove card" }));
  await userEvent.click(within(waiting).getByRole("button", { name: "Remove" }));
  await waitFor(() => expect(screen.queryByRole("listitem", { name: "new@shop.test" })).toBeNull());
});

test("staff charge a card that waits for its account", async () => {
  openAt("/people");
  const card = { brand: "visa", last4: "4242", at: "2026-12-21T00:00:00Z", reason: "" };
  const row = { email: "new@shop.test", price: 15 };
  let state = "on_file";
  answers["GET /api/auth/people/"] = () => Response.json([]);
  answers["GET /api/auth/people/waiting/"] = () =>
    Response.json([{ ...row, card: { ...card, state } }]);
  answers["GET /api/auth/people/charge/"] = () =>
    Response.json({ cards: 1, total_usd: 15, running: false, launched_at: null });
  answers["POST /api/auth/people/waiting/charge/"] = () => {
    state = "paid";
    return Response.json({ waiting: [{ ...row, card: { ...card, state } }] });
  };
  render(<PeopleDialog onClose={() => {}} onActivity={() => {}} />);
  const waiting = within(await screen.findByRole("listitem", { name: "new@shop.test" }));

  await userEvent.click(await waiting.findByRole("button", { name: "Charge $15" }));
  expect(await waiting.findByText("Charge new@shop.test $15 now?")).toBeTruthy();
  await userEvent.click(waiting.getByRole("button", { name: "Charge" }));

  expect(await waiting.findByText("Paid $15 · Visa 4242 · Dec 21")).toBeTruthy();
});

test("a typed email with another price shows its own box before Stripe opens", async () => {
  openAt("/pay?email=ten%40shop.test");
  answers["GET /api/auth/pay-link/?email=ten%40shop.test"] = () =>
    Response.json({ open: true, account: null, box: { ...BOX, button_note: "$10 once." } });
  answers["GET /api/auth/pay-link/?email=other%40shop.test"] = () =>
    Response.json({ open: true, account: null, box: { ...BOX, button_note: "$20 once." } });
  answers["POST /api/auth/pay-link/"] = () =>
    Response.json({ url: "https://stripe.test/cs_1" }, { status: 201 });
  render(<PayPage />);
  const email = await screen.findByLabelText("Your email");
  await userEvent.clear(email);
  await userEvent.type(email, "other@shop.test");

  await userEvent.click(screen.getByRole("button", { name: "Add your card" }));

  expect(await screen.findByText("$20 once.")).toBeTruthy();
  expect(assign).not.toHaveBeenCalled();
  await userEvent.click(screen.getByRole("button", { name: "Add your card" }));
  await waitFor(() => expect(assign).toHaveBeenCalledWith("https://stripe.test/cs_1"));
});
