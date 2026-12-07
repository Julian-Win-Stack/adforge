import { cleanup, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, test, vi } from "vitest";
import { Chat } from "./Chat";
import type { Attachment, Message } from "./api";

// Spec #1330: Share sits next to Download on each finished ad, for the newest video and each
// earlier version. It makes the video's link (or gives back the one that works), copies it,
// and shows it with Copy link and Stop sharing.

const NOW = "2026-12-06T10:00:00Z";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

function said(role: Message["role"], text: string, attachments: Attachment[] = []) {
  return {
    role,
    text,
    level: "" as const,
    created_at: NOW,
    attachments,
    step: null,
    suggested_note: null,
  };
}

function finishedAd(url: string): Attachment {
  return { position: 1, kind: "video", url, scene: null, version: "", finished_ad: true };
}

type Call = { method: string; path: string };

/** Opens a chat whose server holds the shop's link and then one finished video per url, and
 * answers share calls as the server does: one working link per video until it is stopped. */
async function chatWithAds(urls: string[], { shareFails = false, stopFails = false } = {}) {
  const messages: Message[] = [
    said("user", "https://shop.example/mug"),
    ...urls.map((url, index) => said("agent", `Take ${index + 1}.`, [finishedAd(url)])),
  ].map((message, index) => ({ ...message, seq: index + 1 }));
  const calls: Call[] = [];
  const working = new Map<string, string>();
  let made = 0;
  vi.stubGlobal("fetch", async (url: string, init?: RequestInit) => {
    const address = new URL(url, "http://x");
    const method = init?.method ?? "GET";
    if (address.pathname.endsWith("/share/")) {
      calls.push({ method, path: address.pathname });
      if (shareFails) return new Response(null, { status: 500 });
      if (method === "DELETE" && stopFails) return new Response(null, { status: 500 });
      if (method === "DELETE") {
        working.delete(address.pathname);
        return new Response(null, { status: 204 });
      }
      const had = working.get(address.pathname);
      const link = had ?? `https://app.example/watch/code-${++made}`;
      working.set(address.pathname, link);
      return Response.json({ link }, { status: had ? 200 : 201 });
    }
    if (address.pathname.endsWith("/scenes/")) return Response.json([]);
    const after = Number(address.searchParams.get("after") ?? 0);
    return Response.json(messages.filter((message) => message.seq > after));
  });
  // Set up first: it stands in for the clipboard the page writes to.
  const user = userEvent.setup();
  render(
    <Chat
      sessionId="session-1"
      title="Mug"
      sidebarOpen
      onShowSidebar={() => {}}
      onSent={() => {}}
    />,
  );
  await screen.findByRole("region", { name: "Your ads" });
  return { calls, user };
}

function panel() {
  return within(screen.getByRole("region", { name: "Your ads" }));
}

const SHARE = "/api/sessions/session-1/messages/2/attachments/1/share/";

test("Share makes a link anyone can open, copies it, and Stop sharing ends it", async () => {
  const { calls, user } = await chatWithAds(["/media/ad.mp4"]);

  await user.click(panel().getByRole("button", { name: "Share" }));

  const link = (await panel().findByLabelText("Link to share")) as HTMLInputElement;
  expect(link.value).toBe("https://app.example/watch/code-1");
  expect(link.readOnly).toBe(true);
  expect(await navigator.clipboard.readText()).toBe("https://app.example/watch/code-1");
  expect(
    panel().getByText("Link copied. Anyone with it can watch and download this video."),
  ).toBeTruthy();
  expect(calls).toEqual([{ method: "POST", path: SHARE }]);

  await navigator.clipboard.writeText("something else");
  await user.click(panel().getByRole("button", { name: "Copy link" }));
  expect(await navigator.clipboard.readText()).toBe("https://app.example/watch/code-1");
  expect(panel().getByText("Link copied.")).toBeTruthy();

  await user.click(panel().getByRole("button", { name: "Stop sharing" }));
  expect(await panel().findByText("Sharing stopped. That link no longer works.")).toBeTruthy();
  expect(panel().queryByLabelText("Link to share")).toBeNull();
  expect(calls.at(-1)).toEqual({ method: "DELETE", path: SHARE });

  // Sharing again makes a new link: the stopped one never works again.
  await user.click(panel().getByRole("button", { name: "Share" }));
  expect(((await panel().findByLabelText("Link to share")) as HTMLInputElement).value).toBe(
    "https://app.example/watch/code-2",
  );
});

test("Share sits right after Download, and an earlier version is shared from its own row", async () => {
  const { calls, user } = await chatWithAds(["/media/ad.mp4", "/media/ad-2.mp4"]);
  const share = panel().getByRole("button", { name: "Share" });
  expect(panel().getByRole("link", { name: "Download" }).nextElementSibling).toBe(share);

  await user.click(panel().getByRole("button", { name: "Earlier versions" }));
  const list = within(panel().getByRole("list", { name: "Earlier versions" }));
  const row = list.getByRole("listitem");
  const rowShare = within(row).getByRole("button", { name: "Share version 1" });
  expect(within(row).getByRole("link", { name: "Download version 1" }).nextElementSibling).toBe(
    rowShare,
  );
  await user.click(rowShare);

  const link = (await within(row).findByLabelText("Link to share")) as HTMLInputElement;
  expect(link.value).toBe("https://app.example/watch/code-1");
  expect(calls).toEqual([{ method: "POST", path: SHARE }]);
  // The newest video's own box stays closed.
  expect(panel().getAllByLabelText("Link to share")).toHaveLength(1);

  await user.click(panel().getByRole("button", { name: "Share" }));
  expect(calls.at(-1)).toEqual({
    method: "POST",
    path: "/api/sessions/session-1/messages/3/attachments/1/share/",
  });
  expect(panel().getAllByLabelText("Link to share")).toHaveLength(2);
});

test("when copying fails the link is there to copy by hand", async () => {
  const { user } = await chatWithAds(["/media/ad.mp4"]);
  vi.spyOn(navigator.clipboard, "writeText").mockRejectedValue(new Error("not allowed"));

  await user.click(panel().getByRole("button", { name: "Share" }));

  const link = (await panel().findByLabelText("Link to share")) as HTMLInputElement;
  expect(link.value).toBe("https://app.example/watch/code-1");
  expect(
    panel().getByText("Anyone with this link can watch and download this video."),
  ).toBeTruthy();
  expect(panel().queryByText(/Link copied/)).toBeNull();
});

test("a failed share says so and can be tried again", async () => {
  const { calls, user } = await chatWithAds(["/media/ad.mp4"], { shareFails: true });

  await user.click(panel().getByRole("button", { name: "Share" }));

  expect(await panel().findByText("Couldn't make the link. Try again.")).toBeTruthy();
  expect(panel().queryByLabelText("Link to share")).toBeNull();
  await user.click(panel().getByRole("button", { name: "Share" }));
  expect(calls).toHaveLength(2);
});

test("a failed stop says so and keeps the link shown", async () => {
  const { calls, user } = await chatWithAds(["/media/ad.mp4"], { stopFails: true });
  await user.click(panel().getByRole("button", { name: "Share" }));
  await panel().findByLabelText("Link to share");

  await user.click(panel().getByRole("button", { name: "Stop sharing" }));

  expect(await panel().findByText("Couldn't stop sharing. Try again.")).toBeTruthy();
  expect((panel().getByLabelText("Link to share") as HTMLInputElement).value).toBe(
    "https://app.example/watch/code-1",
  );
  expect(calls.at(-1)).toEqual({ method: "DELETE", path: SHARE });
});
