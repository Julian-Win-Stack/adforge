import { cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { App } from "./App";
import { lastChecked, whatItSees } from "./Connections";
import type { GmailConnection, InstantlyConnection } from "./outreachApi";

const WORKING: InstantlyConnection = {
  connected: true,
  problem: "",
  inboxes: 30,
  campaigns: ["Pre-warmed"],
  last_checked_at: null,
  threads: 158,
};

const ACCOUNT: GmailConnection = {
  id: 7,
  address: "jo@gmail.example",
  connected: true,
  problem: "",
  last_checked_at: "2026-12-22T12:00:00Z",
  threads: 14,
};

let instantly: InstantlyConnection;
let gmail: GmailConnection[];
let refusal: string;
let asked: { method: string; path: string; body: unknown }[];
let staff: boolean;

beforeEach(() => {
  instantly = { ...WORKING, last_checked_at: new Date(Date.now() - 4_500).toISOString() };
  gmail = [];
  refusal = "";
  asked = [];
  staff = true;
  localStorage.clear();
  window.history.replaceState(null, "", "/");
  vi.stubGlobal("fetch", async (url: string | URL | Request, init?: RequestInit) => {
    const path = String(url instanceof Request ? url.url : url);
    if (path.endsWith("/api/auth/me/")) {
      return Response.json({ email: "me@example.com", is_staff: staff, records_activity: false });
    }
    if (path.endsWith("/api/outreach/connections/")) {
      return Response.json({ instantly, gmail });
    }
    if (path.includes("/api/outreach/gmail/")) {
      const method = init?.method ?? "GET";
      asked.push({ method, path, body: init?.body ? JSON.parse(String(init.body)) : null });
      if (refusal) return Response.json({ detail: refusal }, { status: 400 });
      gmail = method === "POST" ? [{ ...ACCOUNT, last_checked_at: null, threads: 0 }] : [];
      return new Response(null, { status: 204 });
    }
    return Response.json([]);
  });
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

test("staff open Connections from the menu, see Instantly, and close it", async () => {
  const user = userEvent.setup();
  render(<App />);
  const sidebar = within(await screen.findByRole("navigation", { name: "Chats" }));
  await user.click(sidebar.getByRole("button", { name: "Account options" }));
  await user.click(screen.getByRole("menuitem", { name: "Connections" }));

  const row = within(await screen.findByRole("listitem", { name: "" }));
  expect(row.getByText("Connected")).toBeTruthy();
  expect(row.getByText("30 inboxes · campaign “Pre-warmed”")).toBeTruthy();
  expect(row.getByText(/^Last checked \d seconds ago$/).parentElement?.textContent).toMatch(
    /· 158 outreach threads$/,
  );

  await user.keyboard("{Escape}");
  expect(screen.queryByRole("dialog")).toBeNull();
});

test("/connections says why Instantly is not connected", async () => {
  instantly = { ...WORKING, connected: false, problem: "The server has no Instantly key yet." };
  window.history.replaceState(null, "", "/connections");
  render(<App />);
  const dialog = within(await screen.findByRole("dialog", { name: "Connections" }));
  expect(await dialog.findByText("Not connected")).toBeTruthy();
  expect(dialog.getByText("The server has no Instantly key yet.")).toBeTruthy();
  expect(window.location.pathname).toBe("/");
});

test("a Gmail account is refused with Gmail's reason, connected, and removed", async () => {
  const user = userEvent.setup();
  window.history.replaceState(null, "", "/connections");
  render(<App />);
  const dialog = within(await screen.findByRole("dialog", { name: "Connections" }));
  await user.type(await dialog.findByLabelText("Gmail address"), "jo@gmail.example");
  const password = dialog.getByLabelText<HTMLInputElement>("App password (16 letters)");
  await user.type(password, "abcd efgh ijkl mnop");
  expect(password.type).toBe("password");

  refusal = "Gmail says the address or the app password is wrong.";
  await user.click(dialog.getByRole("button", { name: "Connect" }));
  expect((await dialog.findByRole("alert")).textContent).toBe(refusal);
  expect(password.value).toBe("abcd efgh ijkl mnop");

  refusal = "";
  await user.click(dialog.getByRole("button", { name: "Connect" }));
  expect(await dialog.findByText("jo@gmail.example")).toBeTruthy();
  expect(dialog.getByText("Reading its outreach threads for the first time")).toBeTruthy();
  expect(password.value).toBe("");
  expect(dialog.queryByRole("alert")).toBeNull();
  expect(asked[1]).toEqual({
    method: "POST",
    path: "/api/outreach/gmail/",
    body: { address: "jo@gmail.example", password: "abcd efgh ijkl mnop" },
  });

  await user.click(dialog.getByRole("button", { name: "Remove jo@gmail.example" }));
  await user.click(dialog.getByRole("button", { name: "Keep" }));
  expect(asked).toHaveLength(2);
  await user.click(dialog.getByRole("button", { name: "Remove jo@gmail.example" }));
  await user.click(dialog.getByRole("button", { name: "Remove it" }));
  await waitFor(() => expect(dialog.queryByText("jo@gmail.example")).toBeNull());
  expect(asked[2]).toMatchObject({ method: "DELETE", path: "/api/outreach/gmail/7/" });
  // The row took the focused button with it, and the keyboard still works.
  await user.keyboard("{Escape}");
  expect(screen.queryByRole("dialog")).toBeNull();
});

test("a Gmail account that stopped working says why", async () => {
  gmail = [{ ...ACCOUNT, connected: false, problem: "Gmail isn't answering right now." }];
  window.history.replaceState(null, "", "/connections");
  render(<App />);
  expect(await screen.findByText("Gmail isn't answering right now.")).toBeTruthy();
  expect(screen.getByText("Not connected")).toBeTruthy();
  expect(screen.getByText(/· 14 outreach threads$/)).toBeTruthy();
});

test("a shop never gets Connections", async () => {
  staff = false;
  window.history.replaceState(null, "", "/connections");
  render(<App />);
  await screen.findByRole("navigation", { name: "Chats" });
  await waitFor(() => expect(window.location.pathname).toBe("/"));
  expect(screen.queryByRole("dialog")).toBeNull();
});

test("the row's words", () => {
  const now = Date.parse("2026-12-22T12:00:00Z");
  expect(lastChecked("2026-12-22T12:00:00Z", now)).toBe("Last checked just now");
  expect(lastChecked("2026-12-22T11:59:59Z", now)).toBe("Last checked 1 second ago");
  expect(lastChecked("2026-12-22T11:00:00Z", now)).toBe("Last checked 1 hour ago");
  expect(whatItSees({ ...WORKING, inboxes: 1, campaigns: [] })).toBe("1 inbox · no campaign");
  expect(whatItSees({ ...WORKING, campaigns: ["A", "B"] })).toBe("30 inboxes · campaigns “A”, “B”");
});
