import { cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, test, vi } from "vitest";
import { App } from "./App";

// Staff's statuses on each chat (#1749): a visible pill in the chat's top bar ticks any of the
// statuses staff made, and each chat's row in the list shows them as chips. Staff add,
// rename, recolour and remove statuses in the "Edit statuses" box.

const NOW = "2026-12-15T10:00:00Z";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  window.history.replaceState(null, "", "/");
  localStorage.clear();
});

type Status = { id: number; name: string; tone: string };

const STARTING: Status[] = [
  { id: 1, name: "Fixing", tone: "amber" },
  { id: 2, name: "Fixed", tone: "green" },
  { id: 3, name: "Ready to send", tone: "blue" },
  { id: 4, name: "Already sent", tone: "violet" },
];

/** A server with two chats, `cuff` (open) and `hoops`, for a staff or owner account. */
function serve({
  staff = true,
  cuff = [] as number[],
  hoops = [2] as number[],
  failPuts = false,
  folder = [] as number[],
}) {
  const statuses = STARTING.map((one) => ({ ...one }));
  const calls: { method: string; url: string; body?: unknown }[] = [];
  vi.stubGlobal("fetch", async (url: string, init?: RequestInit) => {
    const method = init?.method ?? "GET";
    const body = init?.body ? JSON.parse(String(init.body)) : undefined;
    if (method !== "GET") calls.push({ method, url, body });
    if (url === "/api/auth/me/") {
      return Response.json({ email: "julian@adforge.test", is_staff: staff, ad_limit: null });
    }
    if (url === "/api/folders/") {
      return Response.json([
        {
          id: "f1",
          name: "Round 1",
          created_at: NOW,
          ...(staff ? { staff_statuses: folder } : {}),
        },
      ]);
    }
    if (url === "/api/folders/f1/staff-statuses/") {
      if (failPuts) return new Response("", { status: 502 });
      return Response.json({ statuses: body.statuses });
    }
    if (url === "/api/sessions/") {
      const row = (id: string, name: string, picked: number[]) => ({
        id,
        name,
        created_at: NOW,
        folder: null,
        ...(staff ? { staff_statuses: picked } : {}),
      });
      return Response.json([row("cuff", "Copper cuff", cuff), row("hoops", "Silver hoops", hoops)]);
    }
    if (url === "/api/staff-statuses/") {
      if (!staff) return new Response("", { status: 403 });
      if (method === "POST") {
        if (statuses.some((one) => one.name.toLowerCase() === body.name.toLowerCase())) {
          return Response.json({ name: ["Another status has this name."] }, { status: 400 });
        }
        const made = { id: 9, name: body.name, tone: "pink" };
        statuses.push(made);
        return Response.json(made, { status: 201 });
      }
      return Response.json(statuses);
    }
    const one = url.match(/^\/api\/staff-statuses\/(\d+)\/$/);
    if (one) {
      const at = statuses.findIndex((status) => status.id === Number(one[1]));
      if (method === "DELETE") {
        statuses.splice(at, 1);
        return new Response(null, { status: 204 });
      }
      const taken = statuses.some(
        (other, i) => i !== at && other.name.toLowerCase() === body.name?.toLowerCase(),
      );
      if (taken) return Response.json({ name: ["Another status has this name."] }, { status: 400 });
      Object.assign(statuses[at], body);
      return Response.json(statuses[at]);
    }
    if (url.endsWith("/notes/")) {
      if (method === "PUT") {
        if (failPuts) return new Response("", { status: 502 });
        return Response.json({ text: "", statuses: body.statuses, updated_at: NOW });
      }
      return Response.json({ text: "", statuses: cuff, updated_at: null });
    }
    return Response.json([]);
  });
  window.history.replaceState(null, "", "/chats/cuff");
  return calls;
}

/** The top bar's status pill. */
function pill() {
  return waitFor(() => {
    const found = document.querySelector<HTMLButtonElement>(".chat-fix-status");
    if (!found) throw new Error("No status pill yet");
    return found;
  });
}

function row(name: string) {
  const list = screen.getByRole("navigation", { name: "Chats" });
  return within(list).getByText(name).closest("li") as HTMLElement;
}

function chip(name: string) {
  return row(name).querySelector<HTMLElement>(".session-fix-status");
}

function chips(name: string) {
  return [
    ...row(name).querySelectorAll<HTMLElement>(".session-more-statuses, .session-fix-status"),
  ].map((one) => one.textContent);
}

test("staff see a chat's last status in full in the list, and how many more it has", async () => {
  serve({ cuff: [1], hoops: [3, 4] });
  render(<App />);

  await screen.findByRole("navigation", { name: "Chats" });
  await waitFor(() => expect(chip("Copper cuff")).not.toBeNull());
  expect(chip("Copper cuff")!.textContent).toBe("Fixing");
  expect(chip("Copper cuff")!.dataset.tone).toBe("amber");
  expect(chips("Silver hoops")).toEqual(["+1", "Already sent"]);
  expect(chip("Silver hoops")!.dataset.tone).toBe("violet");
  expect(row("Silver hoops").querySelector<HTMLElement>(".session-more-statuses")!.title).toBe(
    "Ready to send, Already sent",
  );
});

test("ticking statuses in the top bar saves each and keeps the menu open", async () => {
  const calls = serve({ cuff: [] });
  render(<App />);

  const shown = await pill();
  expect(shown.textContent).toBe("Set status");
  await waitFor(() => row("Copper cuff"));
  expect(chip("Copper cuff")).toBeNull();
  await userEvent.click(shown);
  const menu = screen.getByRole("menu");
  expect(within(menu).getByText("Statuses (only admins see these)")).toBeTruthy();
  expect(
    within(menu)
      .getAllByRole("menuitemcheckbox")
      .map((item) => item.querySelector(".menu-label")!.textContent),
  ).toEqual(["Fixing", "Fixed", "Ready to send", "Already sent"]);
  await userEvent.click(within(menu).getByRole("menuitemcheckbox", { name: "Already sent" }));
  await userEvent.click(within(menu).getByRole("menuitemcheckbox", { name: "Fixing" }));

  // Shown in the menu's order, whatever order they were ticked in.
  expect(chips("Copper cuff")).toEqual(["+1", "Already sent"]);
  expect((await pill()).textContent).toBe("FixingAlready sent");
  expect(
    within(screen.getByRole("menu"))
      .getByRole("menuitemcheckbox", { name: "Fixing" })
      .getAttribute("aria-checked"),
  ).toBe("true");
  await waitFor(() =>
    expect(calls.map((call) => call.body)).toEqual([{ statuses: [4] }, { statuses: [1, 4] }]),
  );
  expect(calls[0].url).toBe("/api/sessions/cuff/notes/");
});

test("one status colours the whole pill", async () => {
  serve({ cuff: [3] });
  render(<App />);

  await waitFor(() => row("Copper cuff"));
  await waitFor(async () => expect((await pill()).textContent).toBe("Ready to send"));
  expect((await pill()).dataset.tone).toBe("blue");
});

test("unticking a status takes it off", async () => {
  const calls = serve({ cuff: [1, 2] });
  render(<App />);

  await waitFor(() => expect(chips("Copper cuff")).toEqual(["+1", "Fixed"]));
  await userEvent.click(await pill());
  await userEvent.click(screen.getByRole("menuitemcheckbox", { name: "Fixing" }));

  expect(chips("Copper cuff")).toEqual(["Fixed"]);
  await waitFor(() => expect(calls.map((call) => call.body)).toEqual([{ statuses: [2] }]));
});

test("a status that doesn't save goes back and says so", async () => {
  serve({ cuff: [1], failPuts: true });
  render(<App />);

  await waitFor(() => expect(chips("Copper cuff")).toEqual(["Fixing"]));
  await userEvent.click(await pill());
  await userEvent.click(screen.getByRole("menuitemcheckbox", { name: "Fixed" }));

  const back = await screen.findByTitle("Couldn't save the status");
  expect(back.textContent).toBe("Fixing");
  expect(chips("Copper cuff")).toEqual(["Fixing"]);
});

test("a shop owner sees neither the pill nor the chips", async () => {
  serve({ staff: false });
  render(<App />);

  await screen.findByRole("navigation", { name: "Chats" });
  await screen.findAllByText("Copper cuff");
  expect(document.querySelector(".chat-fix-status")).toBeNull();
  expect(document.querySelector(".session-fix-status")).toBeNull();
});

test("No status clears them all on the pill and the row", async () => {
  const calls = serve({ cuff: [1, 3] });
  render(<App />);

  await waitFor(() => expect(chips("Copper cuff")).toEqual(["+1", "Ready to send"]));
  await userEvent.click(await pill());
  await userEvent.click(screen.getByRole("menuitem", { name: "No status" }));

  expect((await pill()).textContent).toBe("Set status");
  expect(chip("Copper cuff")).toBeNull();
  await waitFor(() => expect(calls.map((call) => call.body)).toEqual([{ statuses: [] }]));
});

/** Opens the "Edit statuses" box from the pill's menu. */
async function editor() {
  await waitFor(() => row("Copper cuff"));
  await userEvent.click(await pill());
  await userEvent.click(screen.getByRole("menuitem", { name: "Edit statuses…" }));
  return screen.getByRole("dialog", { name: "Edit statuses" });
}

test("staff add a status, and it shows in the menu at once", async () => {
  const calls = serve({});
  render(<App />);

  const box = await editor();
  await userEvent.type(within(box).getByLabelText("New status"), "Waiting on shop{Enter}");

  await waitFor(() => expect(within(box).getByDisplayValue("Waiting on shop")).toBeTruthy());
  expect(calls).toEqual([
    { method: "POST", url: "/api/staff-statuses/", body: { name: "Waiting on shop" } },
  ]);
  expect((within(box).getByLabelText("New status") as HTMLInputElement).value).toBe("");
  await userEvent.click(within(box).getByRole("button", { name: "Done" }));
  await userEvent.click(await pill());
  expect(screen.getByRole("menuitemcheckbox", { name: "Waiting on shop" })).toBeTruthy();
});

test("a name another status has is refused with the server's reason", async () => {
  serve({});
  render(<App />);

  const box = await editor();
  await userEvent.type(within(box).getByLabelText("New status"), "fixed{Enter}");

  expect(await within(box).findByText("Another status has this name.")).toBeTruthy();
});

test("renaming and recolouring a status changes every chip and the pill", async () => {
  const calls = serve({ cuff: [2], hoops: [2] });
  render(<App />);

  const box = await editor();
  const name = within(box).getByDisplayValue("Fixed");
  await userEvent.clear(name);
  await userEvent.type(name, "Done{Enter}");
  await userEvent.click(within(box).getByRole("button", { name: "Colour of Done" }));

  await waitFor(() => expect(chip("Silver hoops")!.textContent).toBe("Done"));
  expect(chip("Copper cuff")!.textContent).toBe("Done");
  expect(chip("Copper cuff")!.dataset.tone).toBe("blue");
  expect((await pill()).textContent).toBe("Done");
  expect(calls).toEqual([
    { method: "PATCH", url: "/api/staff-statuses/2/", body: { name: "Done" } },
    { method: "PATCH", url: "/api/staff-statuses/2/", body: { tone: "blue" } },
  ]);
});

test("removing a status takes it off the chats that had it and keeps the rest", async () => {
  const calls = serve({ cuff: [2], hoops: [1, 2] });
  render(<App />);

  const box = await editor();
  vi.stubGlobal("confirm", () => true);
  await userEvent.click(within(box).getByRole("button", { name: "Remove Fixed" }));

  await waitFor(() => expect(chip("Copper cuff")).toBeNull());
  expect(chips("Silver hoops")).toEqual(["Fixing"]);
  expect((await pill()).textContent).toBe("Set status");
  expect(within(box).queryByDisplayValue("Fixed")).toBeNull();
  expect(calls).toEqual([{ method: "DELETE", url: "/api/staff-statuses/2/", body: undefined }]);
});

test("a rename the server refuses goes back to the saved name and isn't sent again", async () => {
  const calls = serve({});
  render(<App />);

  const box = await editor();
  const name = within(box).getByDisplayValue("Fixed");
  await userEvent.clear(name);
  await userEvent.type(name, "Fixing{Enter}");

  expect(await within(box).findByText("Another status has this name.")).toBeTruthy();
  await waitFor(() => expect((name as HTMLInputElement).value).toBe("Fixed"));
  await userEvent.click(within(box).getByLabelText("New status"));
  expect(calls).toEqual([
    { method: "PATCH", url: "/api/staff-statuses/2/", body: { name: "Fixing" } },
  ]);
});

function folderChips() {
  const toggle = screen.getByRole("button", { name: /^Round 1,/ });
  return [
    ...toggle.querySelectorAll<HTMLElement>(".session-more-statuses, .session-fix-status"),
  ].map((one) => one.textContent);
}

async function folderStatusMenu() {
  await screen.findByRole("button", { name: /^Round 1,/ });
  await userEvent.click(screen.getByRole("button", { name: "Folder options" }));
  await userEvent.click(screen.getByRole("menuitem", { name: "Status" }));
  return screen.getByRole("menu");
}

test("staff tick several statuses on a folder and its row shows them", async () => {
  const calls = serve({ folder: [2] });
  render(<App />);

  await waitFor(() => expect(folderChips()).toEqual(["Fixed"]));
  const menu = await folderStatusMenu();
  await userEvent.click(within(menu).getByRole("menuitemcheckbox", { name: "Already sent" }));
  await userEvent.click(within(menu).getByRole("menuitemcheckbox", { name: "Fixing" }));

  expect(folderChips()).toEqual(["+2", "Already sent"]);
  await waitFor(() =>
    expect(calls).toEqual([
      { method: "PUT", url: "/api/folders/f1/staff-statuses/", body: { statuses: [2, 4] } },
      { method: "PUT", url: "/api/folders/f1/staff-statuses/", body: { statuses: [1, 2, 4] } },
    ]),
  );
});

test("No status clears a folder's statuses", async () => {
  const calls = serve({ folder: [1, 3] });
  render(<App />);

  await waitFor(() => expect(folderChips()).toEqual(["+1", "Ready to send"]));
  await userEvent.click(
    within(await folderStatusMenu()).getByRole("menuitem", { name: "No status" }),
  );

  expect(folderChips()).toEqual([]);
  await waitFor(() => expect(calls.map((call) => call.body)).toEqual([{ statuses: [] }]));
});

test("a folder status that doesn't save goes back and says so", async () => {
  serve({ folder: [1], failPuts: true });
  render(<App />);

  await waitFor(() => expect(folderChips()).toEqual(["Fixing"]));
  await userEvent.click(
    within(await folderStatusMenu()).getByRole("menuitemcheckbox", { name: "Fixed" }),
  );

  expect(await screen.findByText("Couldn't save the folder's status. Try again.")).toBeTruthy();
  expect(folderChips()).toEqual(["Fixing"]);
});

test("removing a status takes it off the folders that had it", async () => {
  serve({ folder: [1, 2] });
  render(<App />);

  await waitFor(() => expect(folderChips()).toEqual(["+1", "Fixed"]));
  const box = await editor();
  vi.stubGlobal("confirm", () => true);
  await userEvent.click(within(box).getByRole("button", { name: "Remove Fixed" }));

  await waitFor(() => expect(folderChips()).toEqual(["Fixing"]));
});

test("a shop owner's folder menu has no Status", async () => {
  serve({ staff: false });
  render(<App />);

  await screen.findByRole("button", { name: /^Round 1,/ });
  await userEvent.click(screen.getByRole("button", { name: "Folder options" }));
  expect(screen.queryByRole("menuitem", { name: "Status" })).toBeNull();
});
