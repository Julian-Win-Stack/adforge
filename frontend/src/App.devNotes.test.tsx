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

const CUFF = "11111111-1111-4111-8111-111111111111";
const MUG = "22222222-2222-4222-8222-222222222222";

function note(chat: string, name: string, version: number | null, text: string): DevNote {
  const video = version !== null;
  return {
    id: chat,
    machine: "prototype",
    chat: { id: chat, name, owner_email: "owner@shop.test" },
    ad: video ? 2 : null,
    version,
    text,
    created_at: "2026-12-20T01:00:00Z",
    updated_at: "2026-12-20T01:00:00Z",
    stamp: video
      ? {
          machine: "prototype",
          branch: "try-real-photo",
          commit: "0123456789abcdef",
          at: "2026-12-19T22:04:00Z",
        }
      : null,
    links: {
      page: `https://app.adforge.test/dev-notes/${chat}`,
      chat: "",
      video: video ? "https://app.adforge.test/media/ad.mp4#t=0" : "",
      clip: "",
      picture: video ? "https://app.adforge.test/media/start.jpg" : "",
    },
  };
}

/** A busy test machine can take more than the usual second to show the app. */
const SLOW = { timeout: 5000 };

const NOTES = [
  note(CUFF, "Copper cuff", 3, "Clasp drawn wrong.\nMore words."),
  note(MUG, "Mug", null, "No ad known."),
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
    // An old link's number answers with its chat's note.
    if (path === `/api/dev-notes/${CUFF}/` || path === "/api/dev-notes/7/") {
      return Response.json(NOTES[0]);
    }
    if (path === `/api/dev-notes/${MUG}/`) return Response.json(NOTES[1]);
    if (path === "/api/sessions/") {
      return Response.json([
        { id: CUFF, name: "Copper cuff", created_at: "2026-12-19T20:00:00Z", folder: null },
      ]);
    }
    if (path === `/api/sessions/${CUFF}/notes/`) return Response.json({ text: "", status: null });
    return Response.json([]);
  });
  vi.spyOn(HTMLMediaElement.prototype, "play").mockResolvedValue(undefined);
  return asked;
}

test.each([CUFF, "7"])(
  "a note's page at /dev-notes/%s shows its words and its video",
  async (id) => {
    serve();
    window.history.replaceState(null, "", `/dev-notes/${id}`);
    render(<App />);

    const page = within(await screen.findByRole("dialog", { name: "Dev note" }, SLOW));
    expect(await page.findByText(/Clasp drawn wrong\./)).toBeTruthy();
    expect(page.getByText(/Ad 2 · Version 3/)).toBeTruthy();
    expect(page.getByText(/^Made on prototype · try-real-photo · 0123456 · /)).toBeTruthy();
    const video = page.getByLabelText("The ad's video");
    expect(video.getAttribute("src")).toBe("https://app.adforge.test/media/ad.mp4#t=0");
    expect(window.location.pathname).toBe("/");
  },
);

test("Go to chat opens the chat the note is in and closes the page", async () => {
  const asked = serve();
  window.history.replaceState(null, "", `/dev-notes/${CUFF}`);
  render(<App />);
  const page = within(await screen.findByRole("dialog", { name: "Dev note" }, SLOW));

  // Found before act: React draws nothing inside it until it ends, so a slow answer never shows.
  const go = await page.findByRole("button", { name: "Go to chat" }, SLOW);
  await act(async () => fireEvent.click(go));

  expect(screen.queryByRole("dialog", { name: "Dev note" })).toBeNull();
  await waitFor(() => expect(asked).toContain(`/api/sessions/${CUFF}/dev-note/`), SLOW);
});

test("the list shows one row per chat, with the ad when known, and opens a note", async () => {
  serve();
  window.history.replaceState(null, "", "/dev-notes");
  render(<App />);

  const list = within(await screen.findByRole("dialog", { name: "Dev notes" }, SLOW));
  const rows = await list.findAllByRole("button", { name: /^Open the note on/ });
  expect(rows.map((row) => row.getAttribute("aria-label"))).toEqual([
    "Open the note on Copper cuff · Ad 2 · v3",
    "Open the note on Mug",
  ]);
  expect(list.getByText("Clasp drawn wrong.")).toBeTruthy();
  expect(list.queryByText("More words.")).toBeNull();
  expect(list.queryByRole("group", { name: "Show" })).toBeNull();

  fireEvent.click(rows[1]);
  const page = within(await screen.findByRole("dialog", { name: "Dev note" }, SLOW));
  expect(await page.findByText("No ad known.")).toBeTruthy();
  fireEvent.click(page.getByRole("button", { name: "← All dev notes" }));
  expect(await screen.findByRole("dialog", { name: "Dev notes" }, SLOW)).toBeTruthy();
});

test("Delete asks once, then removes the note from the list", async () => {
  const asked = serve();
  window.history.replaceState(null, "", "/dev-notes");
  render(<App />);
  const list = within(await screen.findByRole("dialog", { name: "Dev notes" }, SLOW));
  await list.findAllByRole("button", { name: /^Open the note/ });

  fireEvent.click(list.getByRole("button", { name: "Delete the note on Copper cuff · Ad 2 · v3" }));
  const confirm = within(list.getByRole("group", { name: "Delete dev note" }));
  fireEvent.click(confirm.getByRole("button", { name: "Cancel" }));
  expect(list.queryByRole("group", { name: "Delete dev note" })).toBeNull();
  expect(asked.some((path) => path.startsWith("DELETE"))).toBe(false);

  fireEvent.click(list.getByRole("button", { name: "Delete the note on Copper cuff · Ad 2 · v3" }));
  fireEvent.click(
    within(list.getByRole("group", { name: "Delete dev note" })).getByRole("button", {
      name: "Delete",
    }),
  );

  await waitFor(() =>
    expect(list.getAllByRole("button", { name: /^Open the note/ })).toHaveLength(1),
  );
  expect(asked).toContain(`DELETE /api/dev-notes/${CUFF}/`);
  expect(list.getByText("No ad known.")).toBeTruthy();
});

test("a delete that fails says so and keeps the note, and a retry deletes it", async () => {
  serve({ deleteFails: 1 });
  window.history.replaceState(null, "", "/dev-notes");
  render(<App />);
  const list = within(await screen.findByRole("dialog", { name: "Dev notes" }, SLOW));
  await list.findAllByRole("button", { name: /^Open the note/ });
  fireEvent.click(list.getByRole("button", { name: "Delete the note on Copper cuff · Ad 2 · v3" }));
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
