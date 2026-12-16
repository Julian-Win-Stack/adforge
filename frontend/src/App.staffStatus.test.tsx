import { cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, test, vi } from "vitest";
import { App } from "./App";

// Staff's status on each chat (#1749): a visible pill in the chat's top bar sets one of the
// statuses staff made, and each chat's row in the list shows it as a chip. Staff add,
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
  cuff = null as number | null,
  hoops = 2 as number | null,
  failPuts = false,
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
    if (url === "/api/folders/") return Response.json([]);
    if (url === "/api/sessions/") {
      const row = (id: string, name: string, status: number | null) => ({
        id,
        name,
        created_at: NOW,
        folder: null,
        ...(staff ? { staff_status: status } : {}),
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
        return Response.json({ text: "", status: body.status, updated_at: NOW });
      }
      return Response.json({ text: "", status: cuff, updated_at: null });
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

test("staff see each chat's status as a chip in its colour in the list", async () => {
  serve({ cuff: 1, hoops: 4 });
  render(<App />);

  await screen.findByRole("navigation", { name: "Chats" });
  await waitFor(() => expect(chip("Copper cuff")).not.toBeNull());
  expect(chip("Copper cuff")!.textContent).toBe("Fixing");
  expect(chip("Copper cuff")!.dataset.tone).toBe("amber");
  expect(chip("Silver hoops")!.textContent).toBe("Already sent");
  expect(chip("Silver hoops")!.dataset.tone).toBe("violet");
});

test("picking a status in the top bar saves it and changes the row's chip at once", async () => {
  const calls = serve({ cuff: null });
  render(<App />);

  const shown = await pill();
  expect(shown.textContent).toBe("Set status");
  await waitFor(() => row("Copper cuff"));
  expect(chip("Copper cuff")).toBeNull();
  await userEvent.click(shown);
  const menu = screen.getByRole("menu");
  expect(within(menu).getByText("Status (only admins see this)")).toBeTruthy();
  expect(
    within(menu)
      .getAllByRole("menuitemradio")
      .map((item) => item.querySelector(".menu-label")!.textContent),
  ).toEqual(["Fixing", "Fixed", "Ready to send", "Already sent", "No status"]);
  await userEvent.click(within(menu).getByRole("menuitemradio", { name: "Ready to send" }));

  expect(chip("Copper cuff")!.textContent).toBe("Ready to send");
  expect((await pill()).textContent).toBe("Ready to send");
  expect((await pill()).dataset.tone).toBe("blue");
  await waitFor(() =>
    expect(calls).toEqual([
      { method: "PUT", url: "/api/sessions/cuff/notes/", body: { status: 3 } },
    ]),
  );
});

test("a status that doesn't save goes back and says so", async () => {
  serve({ cuff: 1, failPuts: true });
  render(<App />);

  await waitFor(() => row("Copper cuff"));
  await userEvent.click(await pill());
  await userEvent.click(screen.getByRole("menuitemradio", { name: "Fixed" }));

  const back = await screen.findByTitle("Couldn't save the status");
  expect(back.textContent).toBe("Fixing");
  expect(chip("Copper cuff")!.textContent).toBe("Fixing");
});

test("a shop owner sees neither the pill nor the chips", async () => {
  serve({ staff: false });
  render(<App />);

  await screen.findByRole("navigation", { name: "Chats" });
  await screen.findAllByText("Copper cuff");
  expect(document.querySelector(".chat-fix-status")).toBeNull();
  expect(document.querySelector(".session-fix-status")).toBeNull();
});

test("No status clears it on the pill and the row", async () => {
  const calls = serve({ cuff: 1 });
  render(<App />);

  await waitFor(() => row("Copper cuff"));
  await userEvent.click(await pill());
  await userEvent.click(screen.getByRole("menuitemradio", { name: "No status" }));

  expect((await pill()).textContent).toBe("Set status");
  expect(chip("Copper cuff")).toBeNull();
  await waitFor(() => expect(calls.map((call) => call.body)).toEqual([{ status: null }]));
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
  expect(screen.getByRole("menuitemradio", { name: "Waiting on shop" })).toBeTruthy();
});

test("a name another status has is refused with the server's reason", async () => {
  serve({});
  render(<App />);

  const box = await editor();
  await userEvent.type(within(box).getByLabelText("New status"), "fixed{Enter}");

  expect(await within(box).findByText("Another status has this name.")).toBeTruthy();
});

test("renaming and recolouring a status changes every chip and the pill", async () => {
  const calls = serve({ cuff: 2, hoops: 2 });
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

test("removing a status takes it off the chats that had it", async () => {
  const calls = serve({ cuff: 2, hoops: 1 });
  render(<App />);

  const box = await editor();
  vi.stubGlobal("confirm", () => true);
  await userEvent.click(within(box).getByRole("button", { name: "Remove Fixed" }));

  await waitFor(() => expect(chip("Copper cuff")).toBeNull());
  expect(chip("Silver hoops")!.textContent).toBe("Fixing");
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
