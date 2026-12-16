import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, expect, test, vi } from "vitest";
import { Chat } from "./Chat";
import { NotesPanel, useStaffNote } from "./StaffNotes";

// Staff notes (#1749): a staff account's private text on one chat, saved as it is typed.

afterEach(() => {
  cleanup();
  vi.useRealTimers();
  vi.unstubAllGlobals();
  localStorage.clear();
});

type Call = { url: string; method: string; body: unknown; keepalive?: boolean };

/** A server holding `note` for every chat; it records each call. */
function serve(note = "", { failPuts = false } = {}) {
  const calls: Call[] = [];
  vi.stubGlobal("fetch", async (url: string, init?: RequestInit) => {
    const method = init?.method ?? "GET";
    calls.push({
      url,
      method,
      body: init?.body ? JSON.parse(init.body as string) : null,
      keepalive: init?.keepalive,
    });
    if (url.endsWith("/notes/")) {
      if (method === "PUT") {
        if (failPuts) return new Response("", { status: 502 });
        const { text } = JSON.parse(init!.body as string) as { text: string };
        return Response.json({ text, updated_at: "2026-12-16T00:00:00Z" });
      }
      return Response.json({ text: note, updated_at: note ? "2026-12-15T00:00:00Z" : null });
    }
    return Response.json([]);
  });
  return calls;
}

const puts = (calls: Call[]) => calls.filter((call) => call.method === "PUT");

function Harness({ sessionId = "chat-1" }: { sessionId?: string }) {
  const note = useStaffNote(sessionId);
  return <NotesPanel note={note} onClose={() => {}} />;
}

function chat(staff: boolean, sessionId: string | null = "chat-1") {
  return render(
    <Chat
      sessionId={sessionId}
      title="Copper cuff"
      sidebarOpen
      onShowSidebar={() => {}}
      onSent={() => {}}
      staff={staff}
    />,
  );
}

test("staff see a quiet notes button; a shop owner sees none and never asks for notes", async () => {
  const calls = serve();
  chat(true);
  expect(await screen.findByRole("button", { name: "My notes" })).toBeTruthy();
  cleanup();

  calls.length = 0;
  chat(false);
  await waitFor(() => expect(calls.length).toBeGreaterThan(0));
  expect(screen.queryByRole("button", { name: "My notes" })).toBeNull();
  expect(calls.some((call) => call.url.includes("/notes/"))).toBe(false);
});

test("a new chat with no id yet shows no notes button", () => {
  serve();
  chat(true, null);
  expect(screen.queryByRole("button", { name: "My notes" })).toBeNull();
});

test("the button carries a dot once the chat's note isn't blank", async () => {
  serve("Ad 2: clasp wrong.");
  chat(true);
  const button = await screen.findByRole("button", { name: "My notes" });
  await waitFor(() => expect(button.querySelector(".chat-notes-dot")).not.toBeNull());
  cleanup();

  serve("  \n");
  chat(true);
  const blank = await screen.findByRole("button", { name: "My notes" });
  await act(async () => {});
  expect(blank.querySelector(".chat-notes-dot")).toBeNull();
});

test("the button opens and closes the panel, and the panel stays open for the next chat", async () => {
  serve("Ad 2: clasp wrong.");
  chat(true);
  const button = await screen.findByRole("button", { name: "My notes" });
  fireEvent.click(button);
  const box = await screen.findByRole("textbox", { name: "My notes" });
  await waitFor(() => expect((box as HTMLTextAreaElement).value).toBe("Ad 2: clasp wrong."));
  expect(
    screen.getByText("Only admin accounts see this. The shop owner and the agent never do."),
  ).toBeTruthy();
  cleanup();

  serve();
  chat(true, "chat-2");
  expect(await screen.findByRole("textbox", { name: "My notes" })).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "My notes" }));
  expect(screen.queryByRole("textbox", { name: "My notes" })).toBeNull();
});

test("typing saves once after the pause and then says Saved", async () => {
  const calls = serve();
  vi.useFakeTimers();
  render(<Harness />);
  await act(async () => {
    await vi.advanceTimersByTimeAsync(0);
  });
  const box = screen.getByRole("textbox", { name: "My notes" });

  fireEvent.change(box, { target: { value: "C" } });
  await act(async () => {
    await vi.advanceTimersByTimeAsync(300);
  });
  fireEvent.change(box, { target: { value: "Clasp" } });
  await act(async () => {
    await vi.advanceTimersByTimeAsync(300);
  });
  expect(puts(calls)).toHaveLength(0);

  await act(async () => {
    await vi.advanceTimersByTimeAsync(400);
  });
  expect(puts(calls).map((call) => call.body)).toEqual([{ text: "Clasp" }]);
  expect(calls.at(-1)!.url).toBe("/api/sessions/chat-1/notes/");
  expect(screen.getByText("Saved")).toBeTruthy();
});

test("leaving the box saves at once", async () => {
  const calls = serve();
  render(<Harness />);
  const box = await screen.findByRole("textbox", { name: "My notes" });
  await act(async () => {});

  fireEvent.change(box, { target: { value: "Hug offered again." } });
  fireEvent.blur(box);

  await waitFor(() =>
    expect(puts(calls).map((call) => call.body)).toEqual([{ text: "Hug offered again." }]),
  );
  expect(await screen.findByText("Saved")).toBeTruthy();
});

test("a failed save says so, and the next blur tries again", async () => {
  const calls = serve("", { failPuts: true });
  render(<Harness sessionId="chat-fail" />);
  const box = await screen.findByRole("textbox", { name: "My notes" });
  await act(async () => {});

  fireEvent.change(box, { target: { value: "Fault" } });
  fireEvent.blur(box);
  expect(await screen.findByText("Not saved. Check your connection.")).toBeTruthy();

  fireEvent.blur(box);
  await waitFor(() => expect(puts(calls)).toHaveLength(2));
});

test("closing the page sends what is unsaved with keepalive", async () => {
  const calls = serve();
  render(<Harness />);
  const box = await screen.findByRole("textbox", { name: "My notes" });
  await act(async () => {});

  fireEvent.change(box, { target: { value: "Last words" } });
  window.dispatchEvent(new Event("pagehide"));

  await waitFor(() => expect(puts(calls)).toHaveLength(1));
  expect(puts(calls)[0]).toMatchObject({ body: { text: "Last words" }, keepalive: true });
});

test("a late load never rewrites what is being typed", async () => {
  let answer: (response: Response) => void = () => {};
  vi.stubGlobal("fetch", (_url: string, init?: RequestInit) =>
    init?.method === "PUT"
      ? Promise.resolve(Response.json({ text: "", updated_at: null }))
      : new Promise<Response>((resolve) => (answer = resolve)),
  );
  render(<Harness />);
  const box = screen.getByRole("textbox", { name: "My notes" });

  fireEvent.change(box, { target: { value: "typed first" } });
  await act(async () => {
    answer(Response.json({ text: "old note", updated_at: null }));
  });

  expect((box as HTMLTextAreaElement).value).toBe("typed first");
});

test("leaving the chat sends what is unsaved with keepalive", async () => {
  const calls = serve();
  const shown = render(<Harness />);
  const box = await screen.findByRole("textbox", { name: "My notes" });
  await act(async () => {});

  fireEvent.change(box, { target: { value: "Typed then left" } });
  shown.unmount();

  await waitFor(() => expect(puts(calls)).toHaveLength(1));
  expect(puts(calls)[0]).toMatchObject({ body: { text: "Typed then left" }, keepalive: true });
});

test("coming back before the last save is answered keeps the newer text", async () => {
  const gets: string[] = [];
  const sent: unknown[] = [];
  vi.stubGlobal("fetch", (url: string, init?: RequestInit) => {
    if (init?.method === "PUT") {
      sent.push(JSON.parse(String(init.body)));
      // The way-out save never answers; the one on coming back does.
      return init.keepalive
        ? new Promise<Response>(() => {})
        : Promise.resolve(Response.json({ text: "", status: "", updated_at: null }));
    }
    gets.push(url);
    return Promise.resolve(Response.json({ text: "older", status: "", updated_at: null }));
  });
  const first = render(<Harness sessionId="chat-race" />);
  await act(async () => {});
  fireEvent.change(screen.getByRole("textbox", { name: "My notes" }), {
    target: { value: "newer" },
  });
  first.unmount();

  render(<Harness sessionId="chat-race" />);
  await act(async () => {});

  expect((screen.getByRole("textbox", { name: "My notes" }) as HTMLTextAreaElement).value).toBe(
    "newer",
  );
  expect(gets).toHaveLength(1);
  await waitFor(() => expect(sent).toEqual([{ text: "newer" }, { text: "newer" }]));
});

/** A chat with a finished ad, so the Your ads pill shows, on a narrow screen. */
function narrowChatWithAnAd() {
  vi.stubGlobal("matchMedia", (query: string) => ({ matches: query.includes("max-width") }));
  vi.stubGlobal("fetch", async (url: string) => {
    if (url.endsWith("/notes/")) return Response.json({ text: "", status: "", updated_at: null });
    if (url.includes("/messages/") && !/after=[1-9]/.test(url)) {
      return Response.json([
        {
          seq: 1,
          role: "agent",
          level: "",
          text: "Ad 1 is ready.",
          created_at: "2026-12-15T10:00:00Z",
          attachments: [
            {
              position: 1,
              kind: "video",
              url: "/media/ad-1.mp4",
              scene: null,
              ad: 1,
              finished_ad: true,
            },
          ],
          step: null,
          suggested_note: null,
        },
      ]);
    }
    return Response.json([]);
  });
  chat(true);
}

test("on a narrow screen, opening the notes shuts the ads panel and the other way round", async () => {
  narrowChatWithAnAd();
  const ads = await screen.findByRole("button", { name: /Your ads/ });
  fireEvent.click(ads);
  expect(screen.getByRole("region", { name: "Your ads" })).toBeTruthy();

  fireEvent.click(screen.getByRole("button", { name: "My notes" }));
  expect(screen.getByRole("region", { name: "My notes" })).toBeTruthy();
  expect(screen.queryByRole("region", { name: "Your ads" })).toBeNull();

  fireEvent.click(screen.getByRole("button", { name: /Your ads/ }));
  expect(screen.getByRole("region", { name: "Your ads" })).toBeTruthy();
  expect(screen.queryByRole("region", { name: "My notes" })).toBeNull();
});
