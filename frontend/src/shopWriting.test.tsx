import { cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { App } from "./App";
import { ReplyPile } from "./ReplyPile";
import { ShopWritingDialog, withRule } from "./ShopWriting";
import type { Writing } from "./outreachApi";

const LINK_MISSING = "The link is missing: put [their link] in the text.";

let writing: Writing;
let staff: boolean;
let sent: { method: string; path: string; body: unknown }[];
let refuse: string | null;
let reached: { written_again: number; left_edited: number };

beforeEach(() => {
  writing = {
    boxes: {
      automatic_reply: "Hi, free: [their link]\n\nYour [product] is filled in.",
      video_ready: "Rules",
      follow_up: "",
      unclear_reply: "",
      asked_for: "- Keep it short.",
    },
    automatic_reply_on: false,
    automatic_follow_ups_on: false,
    ad_by_itself_on: false,
    late_after_hours: 24,
  };
  staff = true;
  sent = [];
  refuse = null;
  reached = { written_again: 0, left_edited: 0 };
  localStorage.clear();
  window.history.replaceState(null, "", "/");
  vi.stubGlobal("fetch", async (url: string | URL | Request, options?: RequestInit) => {
    const path = String(url instanceof Request ? url.url : url);
    if (path.endsWith("/api/auth/me/")) {
      return Response.json({ email: "me@example.com", is_staff: staff, records_activity: false });
    }
    if (!path.includes("/api/outreach/")) return Response.json([]);
    if (options?.method) {
      const body = JSON.parse(String(options.body)) as {
        boxes?: Partial<Writing["boxes"]>;
        late_after_hours?: number;
      };
      sent.push({ method: options.method, path, body });
      if (refuse) return Response.json({ detail: refuse }, { status: 400 });
      writing = {
        ...writing,
        boxes: { ...writing.boxes, ...body.boxes },
        late_after_hours: body.late_after_hours ?? writing.late_after_hours,
      };
      if (path.endsWith("/pile/")) return new Response(null, { status: 204 });
      return Response.json({ ...writing, ...reached });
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
  ["Automatic follow-up", "automatic-follow-ups", "Automatic reply"],
  ["Make the ad by itself", "ad-by-itself", "Automatic follow-up"],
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

test.each([
  [0, 0, "Saved. It is live."],
  [1, 0, "Saved. 1 waiting draft is being written again."],
  [
    6,
    2,
    "Saved. 6 waiting drafts are being written again. 2 you edited yourself were left as they were.",
  ],
  [0, 1, "Saved. 1 waiting draft you edited yourself was left as it was."],
])("Save says which waiting drafts it reached: %d again, %d left", async (again, left, words) => {
  const user = userEvent.setup();
  const { dialog, box } = await opened();
  reached = { written_again: again, left_edited: left };
  await user.type(box, " more");
  await user.click(dialog.getByRole("button", { name: "Save" }));
  await dialog.findByText(words);
});

test("the hours are saved alone, and words that are no number go to the server to refuse", async () => {
  const user = userEvent.setup();
  const { dialog } = await opened();
  const hours = dialog.getByRole<HTMLInputElement>("textbox", { name: /Hours a shop may wait/ });
  expect(hours.value).toBe("24");
  await user.clear(hours);
  await user.type(hours, "36");
  await user.click(dialog.getByRole("button", { name: "Save" }));
  await dialog.findByText("Saved. It is live.");
  await user.type(hours, "h");
  refuse = "Give the hours as a whole number.";
  await user.click(dialog.getByRole("button", { name: "Save" }));
  await dialog.findByText(refuse);
  expect(hours.value).toBe("36h");
  expect(sent.map((one) => one.body)).toEqual([
    { late_after_hours: 36 },
    { late_after_hours: "36h" },
  ]);
});

test("a rule brought from one shop is in its box, not saved, with the cursor there", async () => {
  const user = userEvent.setup();
  render(
    <ShopWritingDialog
      add={{ kind: "asked_for", text: "Never offer a call." }}
      onClose={vi.fn()}
    />,
  );
  const box = await screen.findByRole<HTMLTextAreaElement>("textbox", {
    name: "An email you ask for",
  });
  expect(box.value).toBe("- Keep it short.\n- Never offer a call.");
  await waitFor(() => expect(document.activeElement).toBe(box)); // Just after it is drawn.
  expect(sent).toEqual([]);
  await user.click(screen.getByRole("button", { name: "Save" }));
  await screen.findByText("Saved. It is live.");
  expect(sent[0].body).toEqual({ boxes: { asked_for: box.value } });
});

test.each([
  ["", "Be kind", "- Be kind"],
  ["- One\n", "- Two\n  lines", "- One\n- Two lines"],
  ["- One\n\nExample:\nHi Tom", "Two", "- One\n- Two\n\nExample:\nHi Tom"],
])("a new rule goes after the last one, before the example", (words, rule, now) => {
  expect(withRule(words, rule)).toBe(now);
});
