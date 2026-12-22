import { cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { App } from "./App";
import { lastChecked, whatItSees } from "./Connections";
import type { InstantlyConnection } from "./outreachApi";

const WORKING: InstantlyConnection = {
  connected: true,
  problem: "",
  inboxes: 30,
  campaigns: ["Pre-warmed"],
  last_checked_at: null,
  threads: 158,
};

let instantly: InstantlyConnection;
let staff: boolean;

beforeEach(() => {
  instantly = { ...WORKING, last_checked_at: new Date(Date.now() - 4_500).toISOString() };
  staff = true;
  localStorage.clear();
  window.history.replaceState(null, "", "/");
  vi.stubGlobal("fetch", async (url: string | URL | Request) => {
    const path = String(url instanceof Request ? url.url : url);
    if (path.endsWith("/api/auth/me/")) {
      return Response.json({ email: "me@example.com", is_staff: staff, records_activity: false });
    }
    if (path.endsWith("/api/outreach/connections/")) return Response.json({ instantly });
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
