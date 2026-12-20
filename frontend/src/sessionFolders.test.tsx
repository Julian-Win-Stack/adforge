import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { App } from "./App";
import type { Folder, Session } from "./api";

const NOW = "2026-09-20T10:00:00Z";

/** Stands in for Django's /api/sessions/ and /api/folders/ endpoints, as chat/api.py keeps
 * them: a session is in one folder or none, a folder sits at the top or in one folder, a
 * folder name is taken once in a place whatever its case, and what was in a removed folder
 * moves up to where it was. */
function fakeBackend() {
  const sessions: Session[] = [];
  const folders: Folder[] = [];
  const requests: { method: string; url: string; body?: unknown }[] = [];
  let deleteRefusal: string | null = null;

  vi.stubGlobal("fetch", async (url: string, init?: RequestInit) => {
    const method = init?.method ?? "GET";
    const body = init?.body ? JSON.parse(String(init.body)) : undefined;
    requests.push({ method, url, body });

    // Signed in as a shop owner, as /api/auth/me/ answers.
    if (url === "/api/auth/me/")
      return Response.json({ email: "owner@shop.example", is_staff: false });

    if (url === "/api/sessions/" && method === "GET") return Response.json(sessions);
    if (url === "/api/folders/") {
      if (method === "GET") return Response.json(folders);
      const name = String(body.name).trim();
      const parent = body.parent ?? null;
      const clash = folders.find(
        (one) => one.name.toLowerCase() === name.toLowerCase() && (one.parent ?? null) === parent,
      );
      if (clash) {
        return Response.json(
          { name: [`There's already a folder called ${clash.name}.`] },
          { status: 400 },
        );
      }
      const folder = { id: `folder-${folders.length + 1}`, name, parent, created_at: NOW };
      folders.push(folder);
      return Response.json(folder, { status: 201 });
    }
    const folderUrl = url.match(/^\/api\/folders\/([\w-]+)\/(\?sessions=delete)?$/);
    if (folderUrl) {
      const index = folders.findIndex((one) => one.id === folderUrl[1]);
      if (method === "DELETE") {
        if (deleteRefusal) return Response.json({ detail: deleteRefusal }, { status: 409 });
        const [removed] = folders.splice(index, 1);
        const up = removed.parent ?? null;
        for (let i = sessions.length - 1; i >= 0; i--) {
          if (sessions[i].folder !== folderUrl[1]) continue;
          if (folderUrl[2]) sessions.splice(i, 1);
          else sessions[i].folder = up;
        }
        for (const child of folders) if (child.parent === removed.id) child.parent = up;
        return new Response(null, { status: 204 });
      }
      folders[index] = { ...folders[index], ...body };
      return Response.json(folders[index]);
    }
    const sessionUrl = url.match(/^\/api\/sessions\/([\w-]+)\/$/);
    if (sessionUrl && method === "DELETE") {
      if (deleteRefusal) return Response.json({ detail: deleteRefusal }, { status: 409 });
      sessions.splice(
        sessions.findIndex((one) => one.id === sessionUrl[1]),
        1,
      );
      return new Response(null, { status: 204 });
    }
    if (sessionUrl && method === "PATCH") {
      const session = sessions.find((one) => one.id === sessionUrl[1])!;
      Object.assign(session, body);
      return Response.json(session);
    }
    const poll = new URL(url, "http://chat.example").pathname.match(
      /^\/api\/sessions\/([\w-]+)\/messages\/$/,
    );
    if (poll) {
      const current = sessions.find((session) => session.id === poll[1])!;
      return Response.json([], {
        headers: { "X-Session-Name": encodeURIComponent(current.name) },
      });
    }
    if (url.match(/^\/api\/sessions\/[\w-]+\/scenes\/$/)) {
      return Response.json([]);
    }
    throw new Error(`Unexpected request: ${method} ${url}`);
  });

  return {
    requests,
    /** A folder named so, at the top or inside the folder given. */
    folder(name: string, parent: string | null = null) {
      const folder = { id: `folder-${folders.length + 1}`, name, parent, created_at: NOW };
      folders.push(folder);
      return folder.id;
    },
    parentOf(id: string) {
      return folders.find((one) => one.id === id)?.parent ?? null;
    },
    /** A session named so, in the folder given; each one added is newer than the last. */
    session(name: string, folder: string | null = null) {
      const session = { id: `session-${sessions.length + 1}`, name, created_at: NOW, folder };
      sessions.unshift(session);
      return session.id;
    },
    /** A session made at the given time, newest first as the server lists them. */
    sessionAt(name: string, at: Date, folder: string | null = null) {
      const session = {
        id: `session-${sessions.length + 1}`,
        name,
        created_at: at.toISOString(),
        folder,
      };
      sessions.push(session);
      sessions.sort((a, b) => b.created_at.localeCompare(a.created_at));
    },
    folderOf(id: string) {
      return sessions.find((one) => one.id === id)!.folder;
    },
    move(id: string, folder: string | null) {
      sessions.find((one) => one.id === id)!.folder = folder;
    },
    rename(id: string, name: string) {
      sessions.find((one) => one.id === id)!.name = name;
    },
    refuseDelete(detail: string) {
      deleteRefusal = detail;
    },
  };
}

/** Renders the app and waits until it has asked who is signed in and shows the chats. */
async function renderApp() {
  const shown = render(<App />);
  await screen.findByRole("navigation", { name: "Chats" });
  return shown;
}

beforeEach(() => {
  vi.useFakeTimers({ shouldAdvanceTime: true });
  vi.setSystemTime(new Date(NOW));
  localStorage.clear();
});

afterEach(() => {
  cleanup();
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

function sidebar() {
  return within(screen.getByRole("navigation", { name: "Chats" }));
}

test("the chat header and sidebar follow a session name changed by a message edit", async () => {
  const server = fakeBackend();
  const id = server.session("Stoneware mug");
  await renderApp();

  const session = await sidebar().findByText("Stoneware mug");
  await act(async () => {
    fireEvent.click(session);
  });
  expect(screen.getAllByText("Stoneware mug")).toHaveLength(2);
  server.rename(id, "Tasse d’été");

  await act(async () => {
    await vi.advanceTimersByTimeAsync(2000);
  });
  expect(screen.getAllByText("Tasse d’été")).toHaveLength(2);
  expect(screen.queryByText("Stoneware mug")).toBeNull();
});

/** The names of the sessions shown outside any folder, top to bottom. */
function looseSessions() {
  return within(screen.getByRole("region", { name: "Not in a folder" }))
    .queryAllByRole("listitem")
    .map((item) => item.querySelector("button")?.textContent);
}

/** The day headings over the chats in no folder, top to bottom, each with its chats. */
function dayGroups() {
  return within(screen.getByRole("region", { name: "Not in a folder" }))
    .getAllByRole("list")
    .map((list) => [
      list.getAttribute("aria-label"),
      within(list)
        .getAllByRole("listitem")
        .map((item) => item.querySelector("button")?.textContent),
    ]);
}

/** The folders, top to bottom, as each one's toggle names it. */
function folderNames() {
  return within(screen.getByRole("list", { name: "Folders" }))
    .getAllByRole("button", { name: /, \d+ chats?$/ })
    .map((button) => button.getAttribute("aria-label"));
}

function setup() {
  return userEvent.setup({ advanceTimers: vi.advanceTimersByTime });
}

test("chats outside folders are grouped under one heading per day, newest day first", async () => {
  // Local times, so the test holds in any time zone: Sunday Dec 6 2026, 10:30 PM.
  vi.setSystemTime(new Date(2026, 11, 6, 22, 30));
  const backend = fakeBackend();
  const lineside = backend.folder("Lineside");
  backend.sessionAt("Pearl earrings", new Date(2026, 11, 6, 21, 40));
  backend.sessionAt("Train tee", new Date(2026, 11, 6, 0, 5));
  backend.sessionAt("Cookie box", new Date(2026, 11, 5, 23, 50));
  backend.sessionAt("Silver hoops", new Date(2026, 11, 3, 17, 30));
  backend.sessionAt("Whale ring", new Date(2026, 11, 3, 10, 0));
  backend.sessionAt("Eddie ad", new Date(2026, 11, 3, 9, 0), lineside);
  backend.sessionAt("Bucket hat", new Date(2026, 11, 1, 14, 0));
  backend.sessionAt("Thaw mug", new Date(2025, 10, 20, 12, 0));
  await renderApp();

  await sidebar().findByRole("button", { name: "Pearl earrings" });
  expect(dayGroups()).toEqual([
    ["Today", ["Pearl earrings", "Train tee"]],
    ["Yesterday", ["Cookie box"]],
    ["Thu, Dec 3", ["Silver hoops", "Whale ring"]],
    ["Tue, Dec 1", ["Bucket hat"]],
    ["Thu, Nov 20, 2025", ["Thaw mug"]],
  ]);
  // A chat in a folder stays in its folder, under no day.
  await setup().click(sidebar().getByRole("button", { name: "Lineside, 1 chat" }));
  expect(
    within(screen.getByRole("list", { name: "Lineside" }))
      .getAllByRole("listitem")
      .map((item) => item.querySelector("button")?.textContent),
  ).toEqual(["Eddie ad"]);
});

test("folders are listed in number order, closed, each saying how many sessions it holds", async () => {
  const backend = fakeBackend();
  const round10 = backend.folder("Round 10");
  const round2 = backend.folder("Round 2");
  backend.session("Mug ad", round2);
  backend.session("Kettle ad", round2);
  backend.session("Lamp ad", round10);
  backend.session("Teapot ad");
  await renderApp();

  await sidebar().findByRole("button", { name: "Round 2, 2 chats" });
  expect(folderNames()).toEqual(["Round 2, 2 chats", "Round 10, 1 chat"]);
  expect(sidebar().queryByRole("button", { name: "Mug ad" })).toBeNull();
  expect(looseSessions()).toEqual(["Teapot ad"]);
});

test("a folder opens to show its sessions, newest first, and closes again", async () => {
  const backend = fakeBackend();
  const round2 = backend.folder("Round 2");
  backend.session("Mug ad", round2);
  backend.session("Kettle ad", round2);
  const user = setup();
  await renderApp();

  const toggle = await sidebar().findByRole("button", { name: "Round 2, 2 chats" });
  await user.click(toggle);

  expect(toggle.getAttribute("aria-expanded")).toBe("true");
  const inside = within(screen.getByRole("list", { name: "Round 2" }));
  expect(inside.getAllByRole("button", { name: /ad$/ }).map((b) => b.textContent)).toEqual([
    "Kettle ad",
    "Mug ad",
  ]);

  await user.click(toggle);
  expect(screen.queryByRole("list", { name: "Round 2" })).toBeNull();
});

test("a folder stays open after the page is loaded again", async () => {
  const backend = fakeBackend();
  const round2 = backend.folder("Round 2");
  backend.session("Mug ad", round2);
  const user = setup();
  const { unmount } = await renderApp();
  await user.click(await sidebar().findByRole("button", { name: "Round 2, 1 chat" }));
  unmount();

  await renderApp();

  await screen.findByRole("list", { name: "Round 2" });
});

test("makes a new named folder", async () => {
  const backend = fakeBackend();
  backend.session("Mug ad");
  const user = setup();
  await renderApp();

  await user.click(await sidebar().findByRole("button", { name: "New folder" }));
  await user.type(screen.getByLabelText("Folder name"), "Round 16{Enter}");

  await sidebar().findByRole("button", { name: "Round 16, 0 chats" });
  expect(backend.requests).toContainEqual({
    method: "POST",
    url: "/api/folders/",
    body: { name: "Round 16" },
  });
  expect(screen.queryByLabelText("Folder name")).toBeNull();
});

test("escape leaves a new folder unmade", async () => {
  fakeBackend();
  const user = setup();
  await renderApp();

  await user.click(await sidebar().findByRole("button", { name: "New folder" }));
  await user.type(screen.getByLabelText("Folder name"), "Round 16{Escape}");

  expect(screen.queryByLabelText("Folder name")).toBeNull();
  expect(screen.queryByRole("button", { name: /Round 16/ })).toBeNull();
});

test("says why a folder can't be made, and keeps what was typed", async () => {
  const backend = fakeBackend();
  backend.folder("Round 3");
  const user = setup();
  await renderApp();

  await user.click(await sidebar().findByRole("button", { name: "New folder" }));
  await user.type(screen.getByLabelText("Folder name"), "round 3{Enter}");

  expect((await screen.findByRole("alert")).textContent).toContain(
    "There's already a folder called Round 3.",
  );
  expect((screen.getByLabelText("Folder name") as HTMLInputElement).value).toBe("round 3");
});

/** Opens the ⋯ menu of the chat named so, in `scope`, and returns its row. */
async function openMenu(user: ReturnType<typeof setup>, name: string, scope = sidebar()) {
  const row = (await scope.findByRole("button", { name })).closest("li")!;
  await user.click(within(row).getByRole("button", { name: "Chat options" }));
  return row;
}

/** The menu's entries, top to bottom, as the owner reads them, a ticked one marked ✓. */
function menuEntries() {
  return [...screen.getByRole("menu").querySelectorAll("[role^=menuitem]")].map(
    (item) => item.textContent,
  );
}

test("a chat's menu offers Rename, Move to folder and Delete, in words, and no loose icons", async () => {
  const backend = fakeBackend();
  backend.folder("Round 2");
  backend.session("Mug ad");
  const user = setup();
  await renderApp();

  const row = await openMenu(user, "Mug ad");
  expect(menuEntries()).toEqual(["Rename", "Move to folder", "Delete"]);
  expect(
    within(row)
      .getAllByRole("button")
      .map((b) => b.getAttribute("aria-label")),
  ).toEqual([null, "Chat options"]);
});

test("Move to folder is offered only when a folder exists", async () => {
  const backend = fakeBackend();
  backend.session("Mug ad");
  const user = setup();
  await renderApp();

  await openMenu(user, "Mug ad");
  expect(menuEntries()).toEqual(["Rename", "Delete"]);
});

test("moves a chat into a folder from its menu, and the folder opens to show it", async () => {
  const backend = fakeBackend();
  backend.folder("Round 2");
  const mug = backend.session("Mug ad");
  backend.session("Kettle ad");
  const user = setup();
  await renderApp();

  await openMenu(user, "Mug ad");
  await user.click(screen.getByRole("menuitem", { name: "Move to folder" }));
  await user.click(screen.getByRole("menuitemradio", { name: "Round 2" }));

  await waitFor(() => expect(backend.folderOf(mug)).toBe("folder-1"));
  expect(looseSessions()).toEqual(["Kettle ad"]);
  expect(within(screen.getByRole("list", { name: "Round 2" })).getByText("Mug ad")).toBeTruthy();
  expect(screen.queryByRole("menu")).toBeNull();
});

test("takes a chat out of its folder", async () => {
  const backend = fakeBackend();
  const round2 = backend.folder("Round 2");
  const mug = backend.session("Mug ad", round2);
  const user = setup();
  await renderApp();

  await user.click(await sidebar().findByRole("button", { name: "Round 2, 1 chat" }));
  await openMenu(user, "Mug ad", within(screen.getByRole("list", { name: "Round 2" })));
  await user.click(screen.getByRole("menuitem", { name: "Move to folder" }));
  await user.click(screen.getByRole("menuitemradio", { name: "No folder" }));

  await waitFor(() => expect(looseSessions()).toEqual(["Mug ad"]));
  expect(backend.folderOf(mug)).toBeNull();
  expect(sidebar().getByRole("button", { name: "Round 2, 0 chats" })).toBeTruthy();
});

test("the folder list ticks the chat's folder, and offers No folder only to a chat in one", async () => {
  const backend = fakeBackend();
  const round2 = backend.folder("Round 2");
  backend.folder("Round 3");
  backend.session("Mug ad", round2);
  backend.session("Kettle ad");
  const user = setup();
  await renderApp();

  await openMenu(user, "Kettle ad");
  await user.click(screen.getByRole("menuitem", { name: "Move to folder" }));
  expect(menuEntries()).toEqual(["Back", "Round 2", "Round 3"]);
  await user.keyboard("{Escape}");
  expect(screen.queryByRole("menu")).toBeNull();

  await user.click(sidebar().getByRole("button", { name: "Round 2, 1 chat" }));
  await openMenu(user, "Mug ad", within(screen.getByRole("list", { name: "Round 2" })));
  await user.click(screen.getByRole("menuitem", { name: "Move to folder" }));
  expect(menuEntries()).toEqual(["Back", "Round 2✓", "Round 3", "No folder"]);
  expect(screen.getByRole("menuitemradio", { name: "Round 2" }).getAttribute("aria-checked")).toBe(
    "true",
  );
  expect(screen.getByRole("menuitemradio", { name: "Round 3" }).getAttribute("aria-checked")).toBe(
    "false",
  );
});

test("the folder list can be left without moving the chat", async () => {
  const backend = fakeBackend();
  backend.folder("Round 2");
  const mug = backend.session("Mug ad");
  const user = setup();
  await renderApp();

  const row = await openMenu(user, "Mug ad");
  await user.click(screen.getByRole("menuitem", { name: "Move to folder" }));
  await user.click(screen.getByRole("menuitem", { name: "Back" }));
  expect(menuEntries()).toEqual(["Rename", "Move to folder", "Delete"]);
  await user.keyboard("{Escape}");

  expect(screen.queryByRole("menu")).toBeNull();
  expect(document.activeElement).toBe(within(row).getByRole("button", { name: "Chat options" }));
  expect(backend.folderOf(mug)).toBeNull();
  expect(backend.requests.some((r) => r.method === "PATCH")).toBe(false);
});

test("the arrow keys go into the folder list and back out of it", async () => {
  const backend = fakeBackend();
  backend.folder("Round 2");
  const mug = backend.session("Mug ad");
  const user = setup();
  await renderApp();

  await openMenu(user, "Mug ad");
  await user.keyboard("{ArrowDown}");
  expect(document.activeElement?.textContent).toBe("Move to folder");
  await user.keyboard("{ArrowRight}");
  expect(menuEntries()).toEqual(["Back", "Round 2"]);
  // The first folder takes the focus, past Back.
  expect(document.activeElement?.textContent).toBe("Round 2");
  await user.keyboard("{ArrowLeft}");
  expect(menuEntries()).toEqual(["Rename", "Move to folder", "Delete"]);
  // Out again, the focus is back on the entry that led in.
  expect(document.activeElement?.textContent).toBe("Move to folder");
  // ArrowRight on an entry with no list under it does nothing.
  await user.keyboard("{ArrowUp}{ArrowRight}");
  expect(menuEntries()).toEqual(["Rename", "Move to folder", "Delete"]);
  expect(document.activeElement?.textContent).toBe("Rename");
  expect(backend.folderOf(mug)).toBeNull();
});

test("on a touch screen Return in the rename box still renames the chat", async () => {
  vi.stubGlobal("matchMedia", (query: string) => ({ matches: query === "(pointer: coarse)" }));
  const backend = fakeBackend();
  backend.session("Mug ad");
  const user = setup();
  await renderApp();

  const row = await openMenu(user, "Mug ad");
  await user.click(screen.getByRole("menuitem", { name: "Rename" }));
  await user.clear(within(row).getByLabelText("Chat name"));
  await user.type(within(row).getByLabelText("Chat name"), "Mug teaser{Enter}");

  await waitFor(() => expect(looseSessions()).toEqual(["Mug teaser"]));
});

test("renames a chat from its menu in the row; Escape leaves the name as it was", async () => {
  const backend = fakeBackend();
  backend.session("Mug ad");
  const user = setup();
  await renderApp();

  let row = await openMenu(user, "Mug ad");
  await user.click(screen.getByRole("menuitem", { name: "Rename" }));
  const name = within(row).getByLabelText("Chat name") as HTMLInputElement;
  expect(name.value).toBe("Mug ad");
  await user.clear(name);
  await user.type(name, "Mug teaser{Escape}");
  expect(within(row).queryByLabelText("Chat name")).toBeNull();
  expect(looseSessions()).toEqual(["Mug ad"]);

  row = await openMenu(user, "Mug ad");
  await user.click(screen.getByRole("menuitem", { name: "Rename" }));
  await user.clear(within(row).getByLabelText("Chat name"));
  await user.type(within(row).getByLabelText("Chat name"), "Mug teaser{Enter}");

  await waitFor(() => expect(looseSessions()).toEqual(["Mug teaser"]));
  expect(backend.requests).toContainEqual({
    method: "PATCH",
    url: "/api/sessions/session-1/",
    body: { name: "Mug teaser" },
  });
});

test("an open folder with nothing in it says Empty, and no helper lines show", async () => {
  const backend = fakeBackend();
  backend.session("Mug ad");
  const user = setup();
  await renderApp();
  await sidebar().findByRole("button", { name: "Mug ad" });
  const nav = screen.getByRole("navigation", { name: "Chats" });
  expect(nav.textContent).not.toMatch(/Group sessions|One agent|session/i);

  await user.click(sidebar().getByRole("button", { name: "New folder" }));
  await user.type(screen.getByLabelText("Folder name"), "Round 3{Enter}");
  await user.click(await sidebar().findByRole("button", { name: "Round 3, 0 chats" }));

  const folder = sidebar().getByRole("button", { name: "Round 3, 0 chats" }).closest("li")!;
  expect(folder.querySelector(".folder-empty")?.textContent).toBe("Empty");
  expect(nav.textContent).not.toMatch(/session|One agent/i);
});

test("drops a dragged session onto a folder to move it there", async () => {
  const backend = fakeBackend();
  backend.folder("Round 2");
  const mug = backend.session("Mug ad");
  await renderApp();

  const session = await sidebar().findByRole("button", { name: "Mug ad" });
  const folder = sidebar().getByRole("button", { name: "Round 2, 0 chats" });
  fireEvent.dragStart(session);
  fireEvent.dragEnter(folder);
  fireEvent.dragOver(folder);
  expect(folder.closest("li")?.classList.contains("drop-target")).toBe(true);
  fireEvent.drop(folder);
  fireEvent.dragEnd(session);

  await waitFor(() => expect(backend.folderOf(mug)).toBe("folder-1"));
  expect(folder.closest("li")?.classList.contains("drop-target")).toBe(false);
});

test("drops a session from a folder onto the loose list to take it out", async () => {
  const backend = fakeBackend();
  const round2 = backend.folder("Round 2");
  const mug = backend.session("Mug ad", round2);
  backend.session("Kettle ad");
  const user = setup();
  await renderApp();

  await user.click(await sidebar().findByRole("button", { name: "Round 2, 1 chat" }));
  const session = within(screen.getByRole("list", { name: "Round 2" })).getByRole("button", {
    name: "Mug ad",
  });
  const loose = screen.getByRole("region", { name: "Not in a folder" });
  fireEvent.dragStart(session);
  fireEvent.dragOver(loose);
  fireEvent.drop(loose);

  await waitFor(() => expect(backend.folderOf(mug)).toBeNull());
});

test("renames a folder", async () => {
  const backend = fakeBackend();
  backend.folder("Rnd 2");
  const user = setup();
  await renderApp();

  const row = (await sidebar().findByRole("button", { name: "Rnd 2, 0 chats" })).closest("li")!;
  await user.click(within(row).getByRole("button", { name: "Folder options" }));
  await user.click(screen.getByRole("menuitem", { name: "Rename folder" }));
  const name = screen.getByLabelText("Folder name");
  expect((name as HTMLInputElement).value).toBe("Rnd 2");
  await user.clear(name);
  await user.type(name, "Round 2{Enter}");

  await sidebar().findByRole("button", { name: "Round 2, 0 chats" });
  expect(backend.requests).toContainEqual({
    method: "PATCH",
    url: "/api/folders/folder-1/",
    body: { name: "Round 2" },
  });
});

test("removing a folder asks first, then keeps its sessions outside any folder", async () => {
  const backend = fakeBackend();
  const round2 = backend.folder("Round 2");
  backend.session("Mug ad", round2);
  const user = setup();
  await renderApp();

  const row = (await sidebar().findByRole("button", { name: "Round 2, 1 chat" })).closest("li")!;
  await user.click(within(row).getByRole("button", { name: "Folder options" }));
  await user.click(screen.getByRole("menuitem", { name: "Remove folder" }));
  expect(row.textContent).toContain("Its 1 chat stays");
  await user.click(within(row).getByRole("button", { name: "Cancel" }));
  expect(backend.requests.some((r) => r.method === "DELETE")).toBe(false);

  await user.click(within(row).getByRole("button", { name: "Folder options" }));
  await user.click(screen.getByRole("menuitem", { name: "Remove folder" }));
  await user.click(within(row).getByRole("button", { name: "Remove" }));

  await waitFor(() => expect(looseSessions()).toEqual(["Mug ad"]));
  expect(screen.queryByRole("button", { name: /Round 2/ })).toBeNull();
});

test("deleting the open session asks first and leaves a new empty chat", async () => {
  const backend = fakeBackend();
  const id = backend.session("Mug ad");
  backend.session("Kettle ad");
  const user = setup();
  await renderApp();

  const session = await sidebar().findByRole("button", { name: "Mug ad" });
  const row = session.closest("li")!;
  await user.click(session);
  const menu = within(row).getByRole("button", { name: "Chat options" });
  await user.click(menu);
  await user.click(screen.getByRole("menuitem", { name: "Delete" }));
  expect(within(row).getByText("Delete this chat? It will be gone from your list.")).toBeTruthy();
  await user.click(within(row).getByRole("button", { name: "Cancel" }));
  expect(backend.requests.some((r) => r.method === "DELETE")).toBe(false);

  await user.click(menu);
  await user.click(screen.getByRole("menuitem", { name: "Delete" }));
  await user.click(within(row).getByRole("button", { name: "Delete" }));

  await waitFor(() => expect(looseSessions()).toEqual(["Kettle ad"]));
  expect(document.querySelector(".chat-title")?.textContent).toBe("New chat");
  expect(backend.requests).toContainEqual({ method: "DELETE", url: `/api/sessions/${id}/` });
});

test("the folder menu can delete all its sessions after showing how many", async () => {
  const backend = fakeBackend();
  const round = backend.folder("Round 2");
  backend.session("Mug ad", round);
  backend.session("Kettle ad", round);
  backend.session("Jacket ad");
  const user = setup();
  await renderApp();

  const row = (await sidebar().findByRole("button", { name: "Round 2, 2 chats" })).closest("li")!;
  await user.click(within(row).getByRole("button", { name: "Folder options" }));
  expect(screen.getByRole("menuitem", { name: "Remove folder" })).toBeTruthy();
  await user.click(screen.getByRole("menuitem", { name: "Delete folder and its 2 chats" }));
  expect(
    within(row).getByText("Delete this folder and its 2 chats? They will be gone from your list."),
  ).toBeTruthy();
  await user.click(within(row).getByRole("button", { name: "Delete" }));

  await waitFor(() => expect(screen.queryByRole("button", { name: /Round 2/ })).toBeNull());
  expect(looseSessions()).toEqual(["Jacket ad"]);
  expect(backend.requests).toContainEqual({
    method: "DELETE",
    url: `/api/folders/${round}/?sessions=delete`,
  });
});

test("the list and open chat follow the server's folder membership when deleting", async () => {
  const backend = fakeBackend();
  const round = backend.folder("Round 2");
  const movedOut = backend.session("Mug ad", round);
  const movedIn = backend.session("Kettle ad");
  const user = setup();
  await renderApp();

  await user.click(await sidebar().findByRole("button", { name: "Kettle ad" }));
  expect(document.querySelector(".chat-title")?.textContent).toBe("Kettle ad");
  backend.move(movedOut, null);
  backend.move(movedIn, round);

  const row = (await sidebar().findByRole("button", { name: "Round 2, 1 chat" })).closest("li")!;
  await user.click(within(row).getByRole("button", { name: "Folder options" }));
  await user.click(screen.getByRole("menuitem", { name: "Delete folder and its 1 chat" }));
  await user.click(within(row).getByRole("button", { name: "Delete" }));

  await waitFor(() => expect(looseSessions()).toEqual(["Mug ad"]));
  expect(document.querySelector(".chat-title")?.textContent).toBe("New chat");
});

test("a delete refused by the server keeps the session and shows the reason", async () => {
  const backend = fakeBackend();
  backend.session("Mug ad");
  const detail =
    "This session is still making an ad. Pause it first, then delete it once the running steps have finished.";
  backend.refuseDelete(detail);
  const user = setup();
  await renderApp();

  const row = (await sidebar().findByRole("button", { name: "Mug ad" })).closest("li")!;
  await user.click(within(row).getByRole("button", { name: "Chat options" }));
  await user.click(screen.getByRole("menuitem", { name: "Delete" }));
  await user.click(within(row).getByRole("button", { name: "Delete" }));

  expect((await sidebar().findByRole("alert")).textContent).toBe(detail);
  expect(looseSessions()).toEqual(["Mug ad"]);
});

test("a blank folder name makes no folder", async () => {
  const backend = fakeBackend();
  const user = setup();
  await renderApp();

  await user.click(await sidebar().findByRole("button", { name: "New folder" }));
  await user.type(screen.getByLabelText("Folder name"), "   {Enter}");

  expect(screen.queryByLabelText("Folder name")).toBeNull();
  expect(backend.requests.some((r) => r.method === "POST")).toBe(false);
});

test("a second Enter while a folder is being made sends nothing more", async () => {
  const backend = fakeBackend();
  const user = setup();
  await renderApp();

  await user.click(await sidebar().findByRole("button", { name: "New folder" }));
  await user.type(screen.getByLabelText("Folder name"), "Round 16");
  const name = screen.getByLabelText("Folder name");
  fireEvent.submit(name.closest("form")!);
  fireEvent.submit(name.closest("form")!);

  await sidebar().findByRole("button", { name: "Round 16, 0 chats" });
  expect(backend.requests.filter((r) => r.method === "POST")).toHaveLength(1);
});

test("a session in a folder the list doesn't have shows outside any folder", async () => {
  const backend = fakeBackend();
  backend.session("Mug ad", "folder-gone");
  await renderApp();

  await sidebar().findByRole("button", { name: "Mug ad" });
  expect(looseSessions()).toEqual(["Mug ad"]);
});

test("says so when the folders can't be listed, and still lists the sessions", async () => {
  const backend = fakeBackend();
  backend.session("Mug ad");
  const answer = globalThis.fetch;
  vi.stubGlobal("fetch", (url: string, init?: RequestInit) =>
    url === "/api/folders/" ? Promise.reject(new TypeError("Failed to fetch")) : answer(url, init),
  );
  await renderApp();

  expect((await screen.findByRole("alert")).textContent).toBe("Couldn't load your folders.");
  expect(looseSessions()).toEqual(["Mug ad"]);
});

test("the chat scrolling leaves a session's menu open; the sidebar scrolling closes it", async () => {
  const backend = fakeBackend();
  backend.folder("Round 2");
  backend.session("Mug ad");
  const user = setup();
  await renderApp();

  const row = (await sidebar().findByRole("button", { name: "Mug ad" })).closest("li")!;
  await user.click(within(row).getByRole("button", { name: "Chat options" }));
  fireEvent.scroll(screen.getByRole("list", { name: "Conversation" }));
  expect(screen.getByRole("menu")).toBeTruthy();

  fireEvent.scroll(row.closest(".session-groups")!);
  expect(screen.queryByRole("menu")).toBeNull();
});

test("the menu works by keyboard: arrows move, Enter picks, Escape closes", async () => {
  const backend = fakeBackend();
  backend.folder("Round 2");
  backend.folder("Round 3");
  const mug = backend.session("Mug ad");
  const user = setup();
  await renderApp();

  await openMenu(user, "Mug ad");
  await waitFor(() => expect(document.activeElement?.textContent).toBe("Rename"));
  await user.keyboard("{ArrowDown}");
  expect(document.activeElement?.textContent).toBe("Move to folder");
  await user.keyboard("{ArrowUp}{ArrowUp}");
  expect(document.activeElement?.textContent).toBe("Delete");
  await user.keyboard("{ArrowUp}{Enter}");
  await waitFor(() => expect(document.activeElement?.textContent).toBe("Round 2"));
  await user.keyboard("{ArrowDown}{Enter}");

  await waitFor(() => expect(backend.folderOf(mug)).toBe("folder-2"));
  expect(screen.queryByRole("menu")).toBeNull();
});

test("a folder inside a folder shows when its folder opens, counting every chat inside", async () => {
  const backend = fakeBackend();
  const december = backend.folder("December");
  const round1 = backend.folder("Round 1", december);
  backend.session("Mug ad", round1);
  backend.session("Kettle ad", december);
  const user = setup();
  await renderApp();

  expect(sidebar().queryByRole("button", { name: /^Round 1/ })).toBeNull();
  await user.click(await sidebar().findByRole("button", { name: "December, 2 chats" }));

  const inside = screen.getByRole("list", { name: "Folders in December" });
  await user.click(within(inside).getByRole("button", { name: "Round 1, 1 chat" }));
  expect(within(screen.getByRole("list", { name: "Round 1" })).getByText("Mug ad")).toBeTruthy();
  expect(
    within(screen.getByRole("list", { name: "December" })).getByText("Kettle ad"),
  ).toBeTruthy();
});

test("makes a folder inside a folder from its menu", async () => {
  const backend = fakeBackend();
  const december = backend.folder("December");
  const user = setup();
  await renderApp();

  const row = (await sidebar().findByRole("button", { name: "December, 0 chats" })).closest("li")!;
  await user.click(within(row).getByRole("button", { name: "Folder options" }));
  await user.click(screen.getByRole("menuitem", { name: "New folder inside" }));
  await user.type(screen.getByLabelText("Folder name"), "Round 1{Enter}");

  const inside = await screen.findByRole("list", { name: "Folders in December" });
  within(inside).getByRole("button", { name: "Round 1, 0 chats" });
  expect(backend.requests).toContainEqual({
    method: "POST",
    url: "/api/folders/",
    body: { name: "Round 1", parent: december },
  });
});

test("drops a dragged folder onto another folder to put it inside", async () => {
  const backend = fakeBackend();
  const december = backend.folder("December");
  const round1 = backend.folder("Round 1");
  await renderApp();

  const dragged = await sidebar().findByRole("button", { name: "Round 1, 0 chats" });
  const target = sidebar().getByRole("button", { name: "December, 0 chats" });
  fireEvent.dragStart(dragged);
  fireEvent.dragOver(target);
  expect(target.closest("li")?.classList.contains("drop-target")).toBe(true);
  fireEvent.drop(target);
  fireEvent.dragEnd(dragged);

  await waitFor(() => expect(backend.parentOf(round1)).toBe(december));
  await screen.findByRole("list", { name: "Folders in December" });
});

test("a folder can't be dropped inside itself or a folder inside it", async () => {
  const backend = fakeBackend();
  const december = backend.folder("December");
  backend.folder("Round 1", december);
  localStorage.setItem("adforge.open-folders", JSON.stringify([december]));
  await renderApp();

  const outer = await sidebar().findByRole("button", { name: "December, 0 chats" });
  const inner = sidebar().getByRole("button", { name: "Round 1, 0 chats" });
  fireEvent.dragStart(outer);
  for (const target of [outer, inner]) {
    fireEvent.dragOver(target);
    expect(target.closest("li")?.classList.contains("drop-target")).toBe(false);
    fireEvent.drop(target);
  }
  fireEvent.dragEnd(outer);

  expect(backend.requests.some((r) => r.method === "PATCH")).toBe(false);
});

test("drops a folder from inside a folder onto the loose list to bring it to the top", async () => {
  const backend = fakeBackend();
  const december = backend.folder("December");
  const round1 = backend.folder("Round 1", december);
  localStorage.setItem("adforge.open-folders", JSON.stringify([december]));
  await renderApp();

  const dragged = await sidebar().findByRole("button", { name: "Round 1, 0 chats" });
  const loose = screen.getByRole("region", { name: "Not in a folder" });
  fireEvent.dragStart(dragged);
  fireEvent.dragOver(loose);
  fireEvent.drop(loose);

  await waitFor(() => expect(backend.parentOf(round1)).toBeNull());
});

test("a closed folder opens when a drag rests on it", async () => {
  const backend = fakeBackend();
  backend.folder("December");
  backend.session("Mug ad");
  await renderApp();

  const session = await sidebar().findByRole("button", { name: "Mug ad" });
  const folder = sidebar().getByRole("button", { name: "December, 0 chats" });
  fireEvent.dragStart(session);
  fireEvent.dragOver(folder);
  expect(folder.getAttribute("aria-expanded")).toBe("false");
  await act(async () => {
    vi.advanceTimersByTime(700);
  });

  expect(folder.getAttribute("aria-expanded")).toBe("true");
  fireEvent.dragEnd(session);
});

test("moves a folder into another from its menu, the list naming each folder's place", async () => {
  const backend = fakeBackend();
  const december = backend.folder("December");
  backend.folder("Round 1", december);
  const shopA = backend.folder("Shop A");
  const user = setup();
  await renderApp();

  const row = (await sidebar().findByRole("button", { name: "Shop A, 0 chats" })).closest("li")!;
  await user.click(within(row).getByRole("button", { name: "Folder options" }));
  await user.click(screen.getByRole("menuitem", { name: "Move to folder" }));
  const choices = screen.getAllByRole("menuitemradio").map((one) => one.textContent);
  expect(choices).toEqual(["December", "December / Round 1"]);
  await user.click(screen.getByRole("menuitemradio", { name: "December / Round 1" }));

  await waitFor(() => expect(backend.parentOf(shopA)).toBe("folder-2"));
});

test("removing a folder inside a folder moves its chats up into that folder", async () => {
  const backend = fakeBackend();
  const december = backend.folder("December");
  const round1 = backend.folder("Round 1", december);
  const mug = backend.session("Mug ad", round1);
  localStorage.setItem("adforge.open-folders", JSON.stringify([december]));
  const user = setup();
  await renderApp();

  const row = (await sidebar().findByRole("button", { name: "Round 1, 1 chat" })).closest("li")!;
  await user.click(within(row).getByRole("button", { name: "Folder options" }));
  await user.click(screen.getByRole("menuitem", { name: "Remove folder" }));
  expect(row.textContent).toContain("Its 1 chat moves into “December”.");
  await user.click(within(row).getByRole("button", { name: "Remove" }));

  await waitFor(() => expect(backend.folderOf(mug)).toBe(december));
  expect(
    within(await screen.findByRole("list", { name: "December" })).getByText("Mug ad"),
  ).toBeTruthy();
});

test("a closed folder a drag only passes over stays closed", async () => {
  const backend = fakeBackend();
  backend.folder("December");
  backend.session("Mug ad");
  await renderApp();

  const session = await sidebar().findByRole("button", { name: "Mug ad" });
  const folder = sidebar().getByRole("button", { name: "December, 0 chats" });
  fireEvent.dragStart(session);
  fireEvent.dragOver(folder);
  fireEvent.dragOver(screen.getByRole("navigation", { name: "Chats" }));
  await act(async () => {
    vi.advanceTimersByTime(700);
  });

  expect(folder.getAttribute("aria-expanded")).toBe("false");
  fireEvent.dragEnd(session);
});
