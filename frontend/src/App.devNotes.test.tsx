import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, expect, test, vi } from "vitest";
import { App } from "./App";
import type { DevNote } from "./api";

// Staff's dev notes pages (spec #1974): one note's page, the list, and Go to chat.

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  window.history.replaceState(null, "", "/");
  localStorage.clear();
});

function note(id: number, scene: number | null, text: string, updated: string): DevNote {
  return {
    id,
    machine: "prototype",
    chat: { id: "cuff", name: "Copper cuff", owner_email: "owner@shop.test" },
    ad: 2,
    version: 3,
    scene,
    start: scene === null ? 0 : 4,
    end: scene === null ? 12 : 9,
    text,
    created_at: updated,
    updated_at: updated,
    stamp: {
      machine: "prototype",
      branch: "try-real-photo",
      commit: "0123456789abcdef",
      at: "2026-12-19T22:04:00Z",
    },
    links: {
      page: `https://app.adforge.test/dev-notes/${id}`,
      chat: "",
      video: `https://app.adforge.test/media/ad.mp4#t=${scene === null ? 0 : 4}`,
      clip: "",
      picture: "https://app.adforge.test/media/start.jpg",
    },
  };
}

/** A busy test machine can take more than the usual second to show the app. */
const SLOW = { timeout: 5000 };

const NOTES = [
  note(8, null, "Whole ad: testing real photos.\nMore words.", "2026-12-20T01:00:00Z"),
  note(7, 2, "Scene 2: clasp drawn wrong.", "2026-12-19T23:00:00Z"),
];

function serve({ staff = true, deleteFails = 0 } = {}) {
  let failsLeft = deleteFails;
  const asked: string[] = [];
  vi.stubGlobal("fetch", async (url: string, init?: RequestInit) => {
    const path = new URL(url, "http://test").pathname;
    asked.push(init?.method === "DELETE" ? `DELETE ${path}` : path);
    if (init?.method === "DELETE") {
      if (failsLeft-- > 0) return Response.json({ detail: "boom" }, { status: 500 });
      return new Response(null, { status: 204 });
    }
    if (path === "/api/auth/me/") {
      return Response.json({ email: "julian@adforge.test", is_staff: staff, ad_limit: null });
    }
    if (path === "/api/dev-notes/") return Response.json(NOTES);
    const one = path.match(/^\/api\/dev-notes\/(\d+)\/$/);
    if (one) return Response.json(NOTES.find((found) => found.id === Number(one[1])));
    if (path === "/api/sessions/") {
      return Response.json([
        { id: "cuff", name: "Copper cuff", created_at: "2026-12-19T20:00:00Z", folder: null },
      ]);
    }
    if (path === "/api/sessions/cuff/notes/") return Response.json({ text: "", status: null });
    return Response.json([]);
  });
  vi.spyOn(HTMLMediaElement.prototype, "play").mockResolvedValue(undefined);
  return asked;
}

test("a note's page shows where it is, its words, the stamp and the video from the scene", async () => {
  serve();
  window.history.replaceState(null, "", "/dev-notes/7");
  render(<App />);

  const page = within(await screen.findByRole("dialog", { name: "Dev note" }, SLOW));
  expect(await page.findByText("Scene 2: clasp drawn wrong.")).toBeTruthy();
  expect(page.getByText(/Ad 2 · Version 3 · Scene 2 \(0:04 to 0:09\)/)).toBeTruthy();
  expect(page.getByText(/^Made on prototype · try-real-photo · 0123456 · /)).toBeTruthy();
  const video = page.getByLabelText("The ad's video");
  expect(video.getAttribute("src")).toBe("https://app.adforge.test/media/ad.mp4#t=4");
  expect(window.location.pathname).toBe("/");
});

test("Go to chat opens the chat the note is in and closes the page", async () => {
  const asked = serve();
  window.history.replaceState(null, "", "/dev-notes/7");
  render(<App />);
  const page = within(await screen.findByRole("dialog", { name: "Dev note" }, SLOW));

  // Found before act: React draws nothing inside it until it ends, so a slow answer never shows.
  const go = await page.findByRole("button", { name: "Go to chat" }, SLOW);
  await act(async () => fireEvent.click(go));

  expect(screen.queryByRole("dialog", { name: "Dev note" })).toBeNull();
  await waitFor(() => expect(asked).toContain("/api/sessions/cuff/dev-notes/"), SLOW);
});

test("the list shows every note newest first, filters by kind, and opens a note", async () => {
  serve();
  window.history.replaceState(null, "", "/dev-notes");
  render(<App />);

  const list = within(await screen.findByRole("dialog", { name: "Dev notes" }, SLOW));
  const rows = await list.findAllByRole("button", { name: /^Open the note on Copper cuff/ });
  expect(rows.map((row) => row.getAttribute("aria-label"))).toEqual([
    "Open the note on Copper cuff, Ad 2 · v3 · Whole ad",
    "Open the note on Copper cuff, Ad 2 · v3 · Scene 2",
  ]);
  expect(list.getByText("Whole ad: testing real photos.")).toBeTruthy();
  expect(list.queryByText("More words.")).toBeNull();

  fireEvent.click(list.getByRole("button", { name: "Scenes" }));
  expect(list.getAllByRole("button", { name: /^Open the note/ })).toHaveLength(1);
  fireEvent.click(list.getByRole("button", { name: "Whole ad" }));
  expect(list.getAllByRole("button", { name: /^Open the note/ })).toHaveLength(1);
  expect(list.getByText("Whole ad: testing real photos.")).toBeTruthy();

  fireEvent.click(list.getByRole("button", { name: /^Open the note/ }));
  const page = within(await screen.findByRole("dialog", { name: "Dev note" }, SLOW));
  expect(await page.findByText(/Whole ad: testing real photos\./)).toBeTruthy();
  fireEvent.click(page.getByRole("button", { name: "← All dev notes" }));
  expect(await screen.findByRole("dialog", { name: "Dev notes" }, SLOW)).toBeTruthy();
});

test("Delete asks once, then removes the note from the list", async () => {
  const asked = serve();
  window.history.replaceState(null, "", "/dev-notes");
  render(<App />);
  const list = within(await screen.findByRole("dialog", { name: "Dev notes" }, SLOW));
  await list.findAllByRole("button", { name: /^Open the note/ });

  fireEvent.click(
    list.getByRole("button", { name: "Delete the note on Copper cuff, Ad 2 · v3 · Scene 2" }),
  );
  const confirm = within(list.getByRole("group", { name: "Delete dev note" }));
  fireEvent.click(confirm.getByRole("button", { name: "Cancel" }));
  expect(list.queryByRole("group", { name: "Delete dev note" })).toBeNull();
  expect(asked.some((path) => path.startsWith("DELETE"))).toBe(false);

  fireEvent.click(
    list.getByRole("button", { name: "Delete the note on Copper cuff, Ad 2 · v3 · Scene 2" }),
  );
  fireEvent.click(
    within(list.getByRole("group", { name: "Delete dev note" })).getByRole("button", {
      name: "Delete",
    }),
  );

  await waitFor(() =>
    expect(list.getAllByRole("button", { name: /^Open the note/ })).toHaveLength(1),
  );
  expect(asked).toContain("DELETE /api/dev-notes/7/");
  expect(list.getByText("Whole ad: testing real photos.")).toBeTruthy();
});

test("a delete that fails says so and keeps the note, and a retry deletes it", async () => {
  serve({ deleteFails: 1 });
  window.history.replaceState(null, "", "/dev-notes");
  render(<App />);
  const list = within(await screen.findByRole("dialog", { name: "Dev notes" }, SLOW));
  await list.findAllByRole("button", { name: /^Open the note/ });
  fireEvent.click(
    list.getByRole("button", { name: "Delete the note on Copper cuff, Ad 2 · v3 · Scene 2" }),
  );
  const confirm = within(list.getByRole("group", { name: "Delete dev note" }));

  fireEvent.click(confirm.getByRole("button", { name: "Delete" }));
  expect((await confirm.findByRole("alert")).textContent).toBe("Couldn't delete it. Try again.");
  expect(list.getAllByRole("button", { name: /^Open the note/ })).toHaveLength(2);

  fireEvent.click(confirm.getByRole("button", { name: "Delete" }));
  await waitFor(() =>
    expect(list.getAllByRole("button", { name: /^Open the note/ })).toHaveLength(1),
  );
});

test("the staff menu opens Dev notes", async () => {
  serve();
  render(<App />);
  fireEvent.click(await screen.findByRole("button", { name: "Account options" }));

  fireEvent.click(await screen.findByRole("menuitem", { name: "Dev notes" }));

  expect(await screen.findByRole("dialog", { name: "Dev notes" }, SLOW)).toBeTruthy();
});

test("a shop owner opening a dev-note link sees the app and nothing of the note", async () => {
  const asked = serve({ staff: false });
  window.history.replaceState(null, "", "/dev-notes/7");
  render(<App />);

  await screen.findAllByText("Copper cuff");
  expect(screen.queryByRole("dialog")).toBeNull();
  expect(asked.some((path) => path.includes("dev-notes"))).toBe(false);
});
