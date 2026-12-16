import { cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, test, vi } from "vitest";
import { App } from "./App";

// Staff's fix status (#1749): a visible pill in the chat's top bar sets Fixing or Fixed by
// hand, and each chat's row in the list shows it as a chip.

const NOW = "2026-12-15T10:00:00Z";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  window.history.replaceState(null, "", "/");
  localStorage.clear();
});

type Status = "fixing" | "fixed" | null;

/** A server with two chats, `cuff` (open) and `hoops`, for a staff or owner account. */
function serve({
  staff = true,
  cuff = null as Status,
  hoops = "fixed" as Status,
  failPuts = false,
}) {
  const puts: unknown[] = [];
  vi.stubGlobal("fetch", async (url: string, init?: RequestInit) => {
    const method = init?.method ?? "GET";
    if (url === "/api/auth/me/") {
      return Response.json({ email: "julian@adforge.test", is_staff: staff, ad_limit: null });
    }
    if (url === "/api/folders/") return Response.json([]);
    if (url === "/api/sessions/") {
      const row = (id: string, name: string, status: Status) => ({
        id,
        name,
        created_at: NOW,
        folder: null,
        ...(staff ? { fix_status: status } : {}),
      });
      return Response.json([row("cuff", "Copper cuff", cuff), row("hoops", "Silver hoops", hoops)]);
    }
    if (url.endsWith("/notes/")) {
      if (method === "PUT") {
        puts.push(JSON.parse(String(init?.body)));
        if (failPuts) return new Response("", { status: 502 });
        return Response.json({ text: "", status: "fixed", updated_at: NOW });
      }
      return Response.json({ text: "", status: cuff ?? "", updated_at: null });
    }
    return Response.json([]);
  });
  window.history.replaceState(null, "", "/chats/cuff");
  return puts;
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

test("staff see each chat's status as a chip in the list", async () => {
  serve({ cuff: "fixing", hoops: "fixed" });
  render(<App />);

  await screen.findByRole("navigation", { name: "Chats" });
  await waitFor(() =>
    expect(row("Copper cuff").querySelector(".session-fix-status")).not.toBeNull(),
  );
  expect(row("Copper cuff").querySelector(".session-fix-status")!.textContent).toBe("Fixing");
  expect(row("Silver hoops").querySelector(".session-fix-status")!.textContent).toBe("✓ Fixed");
});

test("picking Fixed in the top bar saves it and changes the row's chip at once", async () => {
  const puts = serve({ cuff: null });
  render(<App />);

  const shown = await pill();
  expect(shown.textContent).toBe("Set status");
  await waitFor(() => row("Copper cuff"));
  expect(row("Copper cuff").querySelector(".session-fix-status")).toBeNull();
  await userEvent.click(shown);
  const menu = screen.getByRole("menu");
  expect(within(menu).getByText("Status (only admins see this)")).toBeTruthy();
  await userEvent.click(within(menu).getByRole("menuitemradio", { name: "Fixed" }));

  expect(row("Copper cuff").querySelector(".session-fix-status")!.textContent).toBe("✓ Fixed");
  expect((await pill()).textContent).toBe("✓ Fixed");
  await waitFor(() => expect(puts).toEqual([{ status: "fixed" }]));
});

test("a status that doesn't save goes back and says so", async () => {
  serve({ cuff: "fixing", failPuts: true });
  render(<App />);

  await waitFor(() => row("Copper cuff"));
  await userEvent.click(await pill());
  await userEvent.click(screen.getByRole("menuitemradio", { name: "Fixed" }));

  const back = await screen.findByTitle("Couldn't save the status");
  expect(back.textContent).toBe("Fixing");
  expect(row("Copper cuff").querySelector(".session-fix-status")!.textContent).toBe("Fixing");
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
  const puts = serve({ cuff: "fixing" });
  render(<App />);

  await waitFor(() => row("Copper cuff"));
  await userEvent.click(await pill());
  await userEvent.click(screen.getByRole("menuitemradio", { name: "No status" }));

  expect((await pill()).textContent).toBe("Set status");
  expect(row("Copper cuff").querySelector(".session-fix-status")).toBeNull();
  await waitFor(() => expect(puts).toEqual([{ status: "" }]));
});
