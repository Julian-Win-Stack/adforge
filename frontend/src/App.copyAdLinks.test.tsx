import { act, cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, test, vi } from "vitest";
import { App } from "./App";
import { SHOWN_MS } from "./CopyAdLinks";

// Staff copy share links to a chat's newest ads from its row in the list (#1755).

const NOW = "2026-12-15T10:00:00Z";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  window.history.replaceState(null, "", "/");
  localStorage.clear();
});

/** Two chats: `cuff` with two finished ads, `hoops` with none. */
function serve({ staff = true } = {}) {
  const posts: string[] = [];
  vi.stubGlobal("fetch", async (url: string, init?: RequestInit) => {
    if (init?.method === "POST") posts.push(url);
    if (url === "/api/sessions/cuff/ad-links/") {
      return Response.json({ links: ["https://x.test/watch/a", "https://x.test/watch/b"] });
    }
    if (url === "/api/auth/me/") {
      return Response.json({ email: "julian@adforge.test", is_staff: staff, ad_limit: null });
    }
    if (url === "/api/folders/") return Response.json([]);
    if (url === "/api/sessions/") {
      const row = (id: string, name: string, ads: number) => ({
        id,
        name,
        created_at: NOW,
        folder: null,
        ...(staff ? { copyable_ads: ads } : {}),
      });
      return Response.json([row("cuff", "Copper cuff", 2), row("hoops", "Silver hoops", 0)]);
    }
    return Response.json([]);
  });
  return posts;
}

function row(name: string) {
  const list = screen.getByRole("navigation", { name: "Chats" });
  return within(list).getByText(name).closest("li") as HTMLElement;
}

function copyButton(name: string) {
  return within(row(name)).queryByRole("button", { name: "Copy ad links" });
}

test("one click copies each ad's share link as numbered lines and opens nothing", async () => {
  const posts = serve();
  const writeText = vi.fn().mockResolvedValue(undefined);
  render(<App />);
  Object.defineProperty(navigator, "clipboard", { value: { writeText }, configurable: true });

  await waitFor(() => expect(copyButton("Copper cuff")).not.toBeNull());
  expect(copyButton("Silver hoops")).toBeNull();
  await userEvent.click(copyButton("Copper cuff")!);

  expect(writeText).toHaveBeenCalledWith("1 . https://x.test/watch/a\n2 . https://x.test/watch/b");
  expect(posts).toEqual(["/api/sessions/cuff/ad-links/"]);
  expect(await within(row("Copper cuff")).findByRole("button", { name: "Copied" })).toBeTruthy();
  expect(window.location.pathname).toBe("/");
  expect(screen.queryByRole("menu")).toBeNull();
});

test("a copy the browser refuses says so", async () => {
  serve();
  const writeText = vi.fn().mockRejectedValue(new Error("denied"));
  render(<App />);
  Object.defineProperty(navigator, "clipboard", { value: { writeText }, configurable: true });

  await waitFor(() => expect(copyButton("Copper cuff")).not.toBeNull());
  await userEvent.click(copyButton("Copper cuff")!);

  expect(
    await within(row("Copper cuff")).findByRole("button", { name: "Couldn't copy" }),
  ).toBeTruthy();
});

test("a shop owner's list has no copy button", async () => {
  serve({ staff: false });
  render(<App />);

  await screen.findAllByText("Copper cuff");
  expect(copyButton("Copper cuff")).toBeNull();
});

test("the button goes back to Copy ad links after a moment", async () => {
  serve();
  const writeText = vi.fn().mockResolvedValue(undefined);
  render(<App />);
  Object.defineProperty(navigator, "clipboard", { value: { writeText }, configurable: true });
  await waitFor(() => expect(copyButton("Copper cuff")).not.toBeNull());
  vi.useFakeTimers({ shouldAdvanceTime: true });
  try {
    await userEvent.click(copyButton("Copper cuff")!);
    await within(row("Copper cuff")).findByRole("button", { name: "Copied" });

    await act(() => vi.advanceTimersByTimeAsync(SHOWN_MS));

    expect(copyButton("Copper cuff")).not.toBeNull();
  } finally {
    vi.useRealTimers();
  }
});
