import { useLayoutEffect } from "react";
import { act, cleanup, render } from "@testing-library/react";
import { afterEach, expect, test, vi } from "vitest";
import { useChatDevNote, type ChatDevNote } from "./DevNotes";
import { DEV_NOTE_DELETED } from "./api";

// How the chat's dev note (spec #1974) saves when saves fail or answer late.

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});
let hook: ChatDevNote;
function Box({ id }: { id: string }) {
  const note = useChatDevNote(id)!;
  useLayoutEffect(() => {
    hook = note;
  });
  return null;
}
const at = { ad: 1, version: 1 };
function server(stored: {
  text: string | null;
  fail: boolean;
  saves: string[];
  hold?: Promise<void>;
}) {
  vi.stubGlobal("fetch", async (_u: string, init?: RequestInit) => {
    const wrap = () =>
      Response.json({ note: stored.text === null ? null : { text: stored.text, links: {} } });
    if (init?.method === "PUT") {
      if (stored.hold) await stored.hold;
      if (stored.fail) return Response.json({}, { status: 500 });
      stored.text = JSON.parse(String(init.body)).text;
      stored.saves.push(stored.text!);
    }
    return wrap();
  });
}
test("deleted note stays deleted after a failed way-out save", async () => {
  const s = { text: "old" as string | null, fail: true, saves: [] as string[] };
  server(s);
  let r!: ReturnType<typeof render>;
  await act(async () => {
    r = render(<Box id="a" />);
  });
  await act(async () => hook.change("old plus", at));
  await act(async () => r.unmount());
  s.fail = false;
  s.text = null;
  window.dispatchEvent(new CustomEvent(DEV_NOTE_DELETED, { detail: "a" }));
  await act(async () => {
    render(<Box id="a" />);
  });
  expect(s.saves).toEqual([]);
});
test("Go to chat on the open chat keeps words whose save is still on its way", async () => {
  let go!: () => void;
  const s = {
    text: "old" as string | null,
    fail: false,
    saves: [] as string[],
    hold: new Promise<void>((r) => (go = r)),
  };
  server(s);
  let r!: ReturnType<typeof render>;
  await act(async () => {
    r = render(<Box key="a" id="c" />);
  });
  await act(async () => {
    hook.change("new words", at);
    hook.saveNow();
  });
  await act(async () => r.rerender(<Box key="a:1" id="c" />));
  expect.soft(hook.text).toBe("new words");
  await act(async () => go());
  expect(hook.text).toBe("new words");
});
test("a note deleted while its save is on the way stays deleted", async () => {
  let go!: () => void;
  const s = {
    text: "old" as string | null,
    fail: false,
    saves: [] as string[],
    hold: new Promise<void>((r) => (go = r)),
  };
  server(s);
  await act(async () => {
    render(<Box id="b" />);
  });
  await act(async () => {
    hook.change("x", at);
    hook.saveNow();
  });
  await act(async () => {
    window.dispatchEvent(new CustomEvent(DEV_NOTE_DELETED, { detail: "b" }));
  });
  await act(async () => go());
  expect(hook.stored).toBeNull();
});
test("stale leftover doesn't overwrite newer saved words", async () => {
  const s = { text: "old" as string | null, fail: true, saves: [] as string[] };
  server(s);
  let r!: ReturnType<typeof render>;
  await act(async () => {
    r = render(<Box id="d" />);
  });
  await act(async () => hook.change("T1", at));
  await act(async () => r.unmount());
  await act(async () => {
    r = render(<Box id="d" />);
  });
  s.fail = false;
  await act(async () => {
    hook.change("T2", at);
    hook.saveNow();
  });
  expect(s.text).toBe("T2");
  await act(async () => r.unmount());
  await act(async () => {
    render(<Box id="d" />);
  });
  expect(s.text).toBe("T2");
});
test("leaving mid-save: older PUT landing last doesn't win", async () => {
  let stored = "";
  const go: (() => void)[] = [];
  vi.stubGlobal("fetch", async (_u: string, init?: RequestInit) => {
    if (init?.method === "PUT") {
      const t = JSON.parse(String(init.body)).text;
      await new Promise<void>((r) => go.push(r));
      stored = t;
    }
    return Response.json({ note: { text: stored, links: {} } });
  });
  let r!: ReturnType<typeof render>;
  await act(async () => {
    r = render(<Box id="e" />);
  });
  await act(async () => {
    hook.change("A", at);
    hook.saveNow();
  });
  await act(async () => hook.change("AB", at));
  await act(async () => r.unmount());
  // Answered newest first, until nothing more is sent.
  while (go.length > 0) await act(async () => go.pop()!());
  expect(stored).toBe("AB");
});

test("the page going away sends unsaved words with keepalive", async () => {
  const kept: unknown[] = [];
  const s = { text: "old" as string | null, fail: false, saves: [] as string[] };
  server(s);
  await act(async () => {
    render(<Box id="f" />);
  });
  const answer = fetch;
  vi.stubGlobal("fetch", (url: string, init?: RequestInit) => {
    kept.push(init?.keepalive);
    return answer(url, init);
  });
  await act(async () => hook.change("last words", at));
  await act(async () => void window.dispatchEvent(new Event("pagehide")));
  expect(s.saves).toEqual(["last words"]);
  expect(kept).toEqual([true]);
});

test("a failed save says so, and the next one carries the words", async () => {
  const s = { text: "old" as string | null, fail: true, saves: [] as string[] };
  server(s);
  await act(async () => {
    render(<Box id="g" />);
  });
  await act(async () => {
    hook.change("words", at);
    hook.saveNow();
  });
  expect(hook.state).toBe("failed");
  s.fail = false;
  await act(async () => hook.saveNow());
  expect(hook.state).toBe("saved");
  expect(s.saves).toEqual(["words"]);
});
