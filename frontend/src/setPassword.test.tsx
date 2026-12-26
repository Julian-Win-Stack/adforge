import { cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { App } from "./App";
import type { Account, FreeAdsLimit } from "./api";

// Ticket #2026: a shop whose own link made its account sets a password from inside the app.

const EMAIL = "hello@copperline.example";
const LINE = "Set a password so you can sign in from anywhere";

const USED: FreeAdsLimit = {
  left: 0,
  free_left: 0,
  asked: false,
  paused: false,
  free_ads: 1,
  month: null,
  offer: {
    kind: "card",
    founder_note: "",
    video: null,
    lines: ["First 20 shops:"],
    note: "",
    button: "Add your card",
    button_note: "",
    small_print: "By adding your card you agree to the {terms}.",
    terms_url: "/terms",
  },
};
const CARD_ADDED: FreeAdsLimit = {
  ...USED,
  left: 30,
  month: { kind: "free_until_launch", left: 30, of: 30, ends_at: "2027-01-22T00:00:00Z" },
  offer: null,
};

/** The server for a signed-in shop whose account is `way` to its first password. */
function fakeServer({
  way = "here" as Account["set_password"] | null,
  limit = USED,
  afterCheck = CARD_ADDED,
  refuse = null as { status: number; body: object } | null,
} = {}) {
  const server = { sent: [] as unknown[], refuse };
  let wayNow = way;
  const account = () => ({
    email: EMAIL,
    is_staff: false,
    ad_limit: limit,
    ...(wayNow && { set_password: wayNow }),
  });
  vi.stubGlobal("fetch", async (url: string, init?: RequestInit) => {
    if (url === "/api/auth/me/") return Response.json(account());
    if (url === "/api/auth/card/check/") {
      return Response.json({
        saved_line: afterCheck.month ? "Your card is saved." : null,
        ad_limit: afterCheck,
      });
    }
    if (url === "/api/auth/password/") {
      server.sent.push(JSON.parse(String(init?.body)));
      if (server.refuse) {
        return Response.json(server.refuse.body, { status: server.refuse.status });
      }
      if (wayNow === "by_email") return Response.json({ mailed_to: EMAIL });
      wayNow = null;
      return Response.json(account());
    }
    return Response.json([]);
  });
  return server;
}

const footButton = () => screen.queryByRole("button", { name: "Set a password" });

beforeEach(() => window.history.replaceState(null, "", "/"));

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

test("a shop sets its password in the app, and the button goes", async () => {
  const server = fakeServer({
    refuse: { status: 400, body: { password: ["This password is too common."] } },
  });
  render(<App />);
  await userEvent.click(await screen.findByRole("button", { name: "Set a password" }));

  const window_ = within(screen.getByRole("dialog", { name: "Set a password" }));
  const box = window_.getByLabelText("Password");
  expect(document.activeElement).toBe(box);
  await userEvent.type(box, "password1");
  await userEvent.click(window_.getByRole("button", { name: "Save password" }));
  expect((await window_.findByRole("alert")).textContent).toBe("This password is too common.");

  server.refuse = null;
  await userEvent.clear(box);
  await userEvent.type(box, "chain-links-4-ever");
  await userEvent.click(window_.getByRole("button", { name: "Save password" }));

  expect(
    await window_.findByText(`Sign in anywhere with ${EMAIL} and your password.`),
  ).toBeTruthy();
  expect(server.sent.at(-1)).toEqual({ password: "chain-links-4-ever" });
  expect(footButton()).toBeNull();
  await userEvent.click(window_.getByRole("button", { name: "Done" }));
  expect(screen.queryByRole("dialog")).toBeNull();
});

test("an email changed on the start page gets a link, and the page says what it ends", async () => {
  const server = fakeServer({ way: "by_email" });
  render(<App />);
  await userEvent.click(await screen.findByRole("button", { name: "Set a password" }));

  const window_ = within(screen.getByRole("dialog", { name: "Set a password" }));
  expect(window_.queryByLabelText("Password")).toBeNull();
  expect(window_.getByText(/link you started with won't open your ads anymore/)).toBeTruthy();
  expect(window_.getByRole("link", { name: "hello@adforge.media" })).toBeTruthy();
  await userEvent.click(window_.getByRole("button", { name: "Email me the link" }));

  expect(await window_.findByText(/We sent a link to hello@copperline\.example/)).toBeTruthy();
  expect(server.sent).toEqual([{}]);
  await userEvent.keyboard("{Escape}");
  expect(footButton()).not.toBeNull();
});

test("after the card, one line asks; Not now hides it and leaves the button", async () => {
  fakeServer();
  window.history.replaceState(null, "", "/?card=saved");
  render(<App />);

  expect(await screen.findByText(LINE)).toBeTruthy();
  // The usage meter reads the new limit a render after the line shows.
  await waitFor(() => expect(screen.queryByRole("button", { name: "See pricing" })).toBeNull());
  await userEvent.click(screen.getByRole("button", { name: "Not now" }));
  expect(screen.queryByText(LINE)).toBeNull();
  expect(footButton()).not.toBeNull();
});

test("the line's Set password opens the window, and the line goes once it is set", async () => {
  fakeServer();
  window.history.replaceState(null, "", "/?card=paid");
  render(<App />);

  await userEvent.click(await screen.findByRole("button", { name: "Set password" }));
  await userEvent.type(screen.getByLabelText("Password"), "chain-links-4-ever");
  await userEvent.click(screen.getByRole("button", { name: "Save password" }));
  await waitFor(() => expect(screen.queryByText(LINE)).toBeNull());
});

test.each([
  ["the account has a password", { way: null }],
  ["Stripe's page was left with no card", { afterCheck: USED }],
])("nothing asks when %s", async (_, given) => {
  fakeServer(given);
  window.history.replaceState(null, "", "/?card=saved");
  render(<App />);
  // Read from the check's answer, so it has arrived.
  if (!("afterCheck" in given)) await screen.findByText("Your card is saved.");
  else await screen.findByRole("button", { name: "See pricing" });
  await waitFor(() => expect(window.location.search).toBe(""));
  expect(screen.queryByText(LINE)).toBeNull();
  if (!("afterCheck" in given)) expect(footButton()).toBeNull();
});
