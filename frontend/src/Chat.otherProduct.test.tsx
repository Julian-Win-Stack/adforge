import { cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, test, vi } from "vitest";
import { Chat } from "./Chat";
import type { Message, OtherProduct } from "./api";

// Another product asked about in a chat: its photo, name and button, and being moved to the
// chat the app opened for it.

const TALON: OtherProduct = {
  id: 7,
  name: "Chicken Talon",
  photo: "https://cdn.shop.example/talon.jpg",
  link: "https://shop.example/products/talon",
  full_chat: false,
  opened: null,
};
const MOVED = "Your Chicken Talon ad is in a new chat. I moved you there.";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

function said(seq: number, role: Message["role"], text: string, other?: OtherProduct): Message {
  return {
    seq,
    role,
    text,
    level: role === "notice" ? "info" : "",
    created_at: "2026-12-30T10:00:00Z",
    attachments: [],
    step: null,
    suggested_note: null,
    other_product: other ?? null,
  };
}

/** Opens a chat holding `messages`, which more can be added to. Gives the chats gone to. */
function open(
  messages: Message[],
  press: () => Response = () => Response.json({}),
  theirs = false,
) {
  const gone: string[] = [];
  vi.stubGlobal("fetch", async (raw: string, request?: RequestInit) => {
    const url = new URL(raw, "http://x");
    if (request?.method === "POST" && url.pathname.endsWith("/other-products/7/open/"))
      return press();
    const after = Number(url.searchParams.get("after") ?? 0);
    return Response.json(messages.filter(({ seq }) => seq > after));
  });
  render(
    <Chat
      sessionId="old"
      title="Steel Rod"
      sidebarOpen
      someoneElses={theirs}
      onShowSidebar={() => {}}
      onSent={() => {}}
      onNewChat={(id) => gone.push(id)}
    />,
  );
  return gone;
}

test("a product found by name shows its photo and name, and one press goes to its chat", async () => {
  const gone = open([said(1, "agent", "I found this on your site.", TALON)], () =>
    Response.json({ session: "new" }, { status: 201 }),
  );

  const card = await screen.findByRole("group", { name: "Chicken Talon" });
  expect(card.querySelector("img")?.src).toBe(TALON.photo);
  expect(within(card).getByText(/Not the right one\? Paste its link here\./)).toBeTruthy();
  await userEvent.click(within(card).getByRole("button", { name: "Make this ad" }));
  await waitFor(() => expect(gone).toEqual(["new"]));
});

test("a press that can't start now says why", async () => {
  const gone = open([said(1, "agent", "I found this on your site.", TALON)], () =>
    Response.json({ detail: "Two of your chats are making ads right now." }, { status: 409 }),
  );
  await userEvent.click(await screen.findByRole("button", { name: "Make this ad" }));
  expect(await screen.findByText("Two of your chats are making ads right now.")).toBeTruthy();
  expect(gone).toEqual([]);
});

test("an owner in the chat as the app opens another is moved there", async () => {
  const messages = [said(1, "user", TALON.link)];
  const gone = open(messages);
  await screen.findByText(/shop\.example/);
  messages.push(said(2, "notice", MOVED, { ...TALON, opened: "new" }));
  await waitFor(() => expect(gone).toEqual(["new"]), { timeout: 4000 });
});

test("opened again later, the old chat stays and has the way there", async () => {
  const moved = said(2, "notice", MOVED, { ...TALON, opened: "new" });
  const gone = open([said(1, "user", TALON.link), moved]);
  const button = await screen.findByRole("button", { name: "Open it" });
  expect(gone).toEqual([]);
  await userEvent.click(button);
  await waitFor(() => expect(gone).toEqual(["new"]));
});

test("staff reading a shop's chat aren't moved with it", async () => {
  const messages = [said(1, "user", TALON.link)];
  const gone = open(messages, undefined, true);
  await screen.findByText(/shop\.example/);
  messages.push(said(2, "notice", MOVED, { ...TALON, opened: "new" }));
  expect(await screen.findByText(MOVED, {}, { timeout: 4000 })).toBeTruthy();
  expect(gone).toEqual([]);
});

test("a full chat has one button for a fresh one", async () => {
  open([said(1, "notice", "This chat is full.", { ...TALON, full_chat: true })]);
  expect(await screen.findByRole("button", { name: "Open a new chat" })).toBeTruthy();
  expect(screen.queryByRole("img")).toBeNull();
});
