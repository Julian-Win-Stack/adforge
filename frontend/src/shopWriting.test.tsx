import { cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { App } from "./App";
import { ReplyPile } from "./ReplyPile";
import type { Writing } from "./outreachApi";

const LINK_MISSING = "The link is missing: put [their link] in the text.";

let writing: Writing;
let staff: boolean;
let sent: { method: string; path: string; body: unknown }[];
let refuse: string | null;

beforeEach(() => {
  writing = {
    boxes: {
      automatic_reply: "Hi, free: [their link]\n\nYour [product] is filled in.",
      video_ready: "Rules",
      follow_up: "",
      unclear_reply: "",
    },
    automatic_reply_on: false,
    ad_by_itself_on: false,
    drafts_waiting: 0,
    drafts_edited: 0,
  };
  staff = true;
  sent = [];
  refuse = null;
  localStorage.clear();
  window.history.replaceState(null, "", "/");
  vi.stubGlobal("fetch", async (url: string | URL | Request, options?: RequestInit) => {
    const path = String(url instanceof Request ? url.url : url);
    if (path.endsWith("/api/auth/me/")) {
      return Response.json({ email: "me@example.com", is_staff: staff, records_activity: false });
    }
    if (!path.includes("/api/outreach/")) return Response.json([]);
    if (options?.method) {
      const body = JSON.parse(String(options.body)) as { boxes?: Partial<Writing["boxes"]> };
      sent.push({ method: options.method, path, body });
      if (refuse) return Response.json({ detail: refuse }, { status: 400 });
      writing = { ...writing, boxes: { ...writing.boxes, ...body.boxes } };
      if (path.endsWith("/pile/")) return new Response(null, { status: 204 });
    }
    return Response.json(writing);
  });
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

async function opened() {
  window.history.replaceState(null, "", "/writing");
  render(<App />);
  const dialog = within(await screen.findByRole("dialog", { name: "How I write to shops" }));
  const box = await dialog.findByRole<HTMLTextAreaElement>("textbox", { name: /Automatic reply/ });
  return { dialog, box };
}

test("staff open it from the menu, change a box and save only that box", async () => {
  const user = userEvent.setup();
  render(<App />);
  const sidebar = within(await screen.findByRole("navigation", { name: "Chats" }));
  await user.click(sidebar.getByRole("button", { name: "Account options" }));
  await user.click(screen.getByRole("menuitem", { name: "How I write to shops" }));

  const box = await screen.findByRole("textbox", { name: "Email with the video link" });
  const save = screen.getByRole<HTMLButtonElement>("button", { name: "Save" });
  expect(save.disabled).toBe(true);
  await user.type(box, " and more");
  await user.click(save);
  await screen.findByText("Saved. It is live.");
  expect(sent).toEqual([
    {
      method: "PUT",
      path: "/api/outreach/writing/",
      body: { boxes: { video_ready: "Rules and more" } },
    },
  ]);
  expect(save.disabled).toBe(true);
  await user.keyboard("{Escape}");
  expect(screen.queryByRole("dialog")).toBeNull();
});

test("what AdForge fills in shows as chips and is put back where the cursor is", async () => {
  const user = userEvent.setup();
  const { dialog, box } = await opened();
  const chips = () =>
    [...document.querySelectorAll("span.shop-words-chip")].map((one) => one.textContent);
  expect(chips()).toEqual(["[their link]", "[product]"]);

  await user.clear(box);
  await user.type(box, "Free: ");
  expect(chips()).toEqual([]);
  await user.click(dialog.getByRole("button", { name: "Put in their link" }));
  expect(box.value).toBe("Free: [their link]");
  expect(chips()).toEqual(["[their link]"]);
});

test("a refused save says why and keeps what was typed", async () => {
  const user = userEvent.setup();
  const { dialog, box } = await opened();
  refuse = LINK_MISSING;
  await user.clear(box);
  await user.type(box, "Hi");
  await user.click(dialog.getByRole("button", { name: "Save" }));
  expect((await dialog.findByRole("alert")).textContent).toBe(LINK_MISSING);
  expect(box.value).toBe("Hi");

  // Closing would lose it, so it asks first.
  const asked = vi.spyOn(window, "confirm").mockReturnValue(false);
  await user.keyboard("{Escape}");
  expect(asked).toHaveBeenCalledOnce();
  expect(screen.getByRole("dialog")).toBeTruthy();
  asked.mockRestore();
});

test.each([
  ["Automatic reply", "automatic-reply", "Make the ad by itself"],
  ["Make the ad by itself", "ad-by-itself", "Automatic reply"],
])("the switch %s turns on alone, and stays off when that failed", async (name, path, other) => {
  const user = userEvent.setup();
  const { dialog } = await opened();
  const onOff = dialog.getByRole("switch", { name });
  refuse = "No.";
  await user.click(onOff);
  await dialog.findByText("No.");
  expect(onOff.getAttribute("aria-checked")).toBe("false");
  refuse = null;
  await user.click(onOff);
  await waitFor(() => expect(onOff.getAttribute("aria-checked")).toBe("true"));
  expect(sent.at(-1)).toEqual({
    method: "POST",
    path: `/api/outreach/${path}/`,
    body: { on: true },
  });
  const left = dialog.getByRole("switch", { name: other });
  expect(left.getAttribute("aria-checked")).toBe("false");
});

test("a shop never gets the page", async () => {
  staff = false;
  window.history.replaceState(null, "", "/writing");
  render(<App />);
  await screen.findByRole("navigation", { name: "Chats" });
  await waitFor(() => expect(window.location.pathname).toBe("/"));
  expect(screen.queryByRole("dialog")).toBeNull();
});

test("staff move a reply to another pile; Escape closes only the menu", async () => {
  const user = userEvent.setup();
  const moved = vi.fn();
  const escaped = vi.fn();
  render(
    <div onKeyDown={(event) => event.key === "Escape" && escaped()}>
      <ReplyPile
        shop="Copperline"
        reply={{ id: 31, pile: "no" }}
        neverWrite={true}
        onMoved={moved}
      />
    </div>,
  );
  expect(screen.getByText("never written to again")).toBeTruthy();
  const pile = screen.getByRole("button", { name: "Reply from Copperline: No" });
  await user.click(pile);
  await user.keyboard("{Escape}");
  expect(screen.queryByRole("menu")).toBeNull();
  expect(escaped).not.toHaveBeenCalled();

  await user.click(pile);
  await user.click(screen.getByRole("menuitemradio", { name: "Clear yes" }));
  await waitFor(() => expect(moved).toHaveBeenCalledOnce());
  expect(sent).toEqual([
    { method: "POST", path: "/api/outreach/messages/31/pile/", body: { pile: "yes" } },
  ]);
  expect(pile.textContent).toBe("Clear yes");
});

test("the waiting drafts are written again on a press, with a question first for changed ones", async () => {
  const user = userEvent.setup();
  writing = { ...writing, drafts_waiting: 3, drafts_edited: 1 };
  const asked = vi.spyOn(window, "confirm").mockReturnValueOnce(false).mockReturnValue(true);
  const { dialog, box } = await opened();
  const again = await dialog.findByRole<HTMLButtonElement>("button", {
    name: "Write again the 3 drafts that are waiting",
  });

  await user.click(again);
  expect(sent).toEqual([]);
  await user.click(again);
  await dialog.findByText("Writing them again. They wait on To send.");
  expect(sent.map((one) => one.path)).toEqual(["/api/outreach/drafts/write-again/"]);

  // Written with the saved rules, so not while there are unsaved ones.
  await user.type(box, " more");
  expect(again.disabled).toBe(true);
  asked.mockRestore();
});
