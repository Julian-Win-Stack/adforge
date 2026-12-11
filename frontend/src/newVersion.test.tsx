import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { useRef, useState } from "react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { apiFetch } from "./api";
import { Composer } from "./Composer";
import { CHECK_EVERY_MS } from "./newVersion";
import { NewVersionBar } from "./NewVersionBar";
import { RepliesProvider } from "./Passages";

// Moving an open tab to the new app after a deploy (issue #1581): it reloads by itself when
// nothing typed or on its way would be lost, and shows a Reload bar until then.

let served: () => Promise<Response>;

beforeEach(() => {
  vi.useFakeTimers();
  served = async () => Response.json({ version: "v2" });
  vi.stubGlobal("fetch", (url: string) =>
    url === "/version.json" ? served() : Promise.resolve(Response.json({})),
  );
});

afterEach(() => {
  cleanup();
  vi.useRealTimers();
  vi.unstubAllGlobals();
  sessionStorage.clear();
});

/** The real message box beside the bar, as the app holds them. */
function App({ reload }: { reload: () => void }) {
  const thread = useRef<HTMLDivElement>(null);
  const [draft, setDraft] = useState("");
  return (
    <RepliesProvider messages={[]}>
      <div ref={thread} />
      <Composer
        thread={thread}
        text={draft}
        onChange={setDraft}
        onSend={async () => {}}
        working={false}
        placeholder="Message"
      />
      <NewVersionBar current="v1" reload={reload} />
    </RepliesProvider>
  );
}

/** Lets the version check's fetch and the state it sets settle. */
async function settle() {
  await act(async () => {
    await vi.advanceTimersByTimeAsync(0);
  });
}

function typeInBox(words: string) {
  fireEvent.change(screen.getByPlaceholderText("Message"), { target: { value: words } });
}

test("a new version with an empty box and nothing on its way reloads by itself", async () => {
  const reload = vi.fn();
  render(<App reload={reload} />);
  await settle();

  expect(reload).toHaveBeenCalledTimes(1);
});

test("the same version served reloads nothing and shows no bar", async () => {
  served = async () => Response.json({ version: "v1" });
  const reload = vi.fn();
  render(<App reload={reload} />);
  await settle();

  expect(reload).not.toHaveBeenCalled();
  expect(screen.queryByText("A new version is ready.")).toBeNull();
});

test("words in the chat box keep the bar up, and emptying the box reloads", async () => {
  served = async () => Response.json({ version: "v1" });
  const reload = vi.fn();
  render(<App reload={reload} />);
  await settle();
  typeInBox("make it brighter");

  served = async () => Response.json({ version: "v2" });
  await act(async () => {
    await vi.advanceTimersByTimeAsync(CHECK_EVERY_MS);
  });

  expect(reload).not.toHaveBeenCalled();
  expect(screen.getByText("A new version is ready.")).toBeTruthy();

  typeInBox("");
  await settle();
  expect(reload).toHaveBeenCalledTimes(1);
});

test("the Reload button reloads at once, words in the box or not", async () => {
  served = async () => Response.json({ version: "v1" });
  const reload = vi.fn();
  render(<App reload={reload} />);
  await settle();
  typeInBox("make it brighter");
  served = async () => Response.json({ version: "v2" });
  await act(async () => {
    document.dispatchEvent(new Event("visibilitychange"));
    await vi.advanceTimersByTimeAsync(0);
  });

  fireEvent.click(screen.getByRole("button", { name: "Reload" }));

  expect(reload).toHaveBeenCalledTimes(1);
});

test("an upload on its way holds the reload until it ends", async () => {
  served = async () => Response.json({ version: "v1" });
  let finish = () => {};
  vi.stubGlobal("fetch", (url: string) =>
    url === "/version.json"
      ? served()
      : new Promise<Response>((resolve) => {
          finish = () => resolve(Response.json({}));
        }),
  );
  const reload = vi.fn();
  render(<App reload={reload} />);
  await settle();
  const form = new FormData();
  form.append("photos", new File(["x"], "ring.jpg", { type: "image/jpeg" }));
  const upload = apiFetch("/api/sessions/1/messages/", { method: "POST", body: form });

  served = async () => Response.json({ version: "v2" });
  await act(async () => {
    await vi.advanceTimersByTimeAsync(CHECK_EVERY_MS);
  });
  expect(reload).not.toHaveBeenCalled();
  expect(screen.getByText("A new version is ready.")).toBeTruthy();

  await act(async () => {
    finish();
    await upload;
  });
  expect(reload).toHaveBeenCalledTimes(1);
});

test("a tab that already reloaded for this version doesn't reload for it again", async () => {
  sessionStorage.setItem("adforge.reloadedFor", "v2");
  const reload = vi.fn();
  render(<App reload={reload} />);
  await settle();
  await act(async () => {
    await vi.advanceTimersByTimeAsync(CHECK_EVERY_MS);
  });

  expect(reload).not.toHaveBeenCalled();
  expect(screen.getByText("A new version is ready.")).toBeTruthy();
});

test("a version check that fails does nothing, and the next one still works", async () => {
  served = async () => {
    throw new TypeError("Failed to fetch");
  };
  const reload = vi.fn();
  render(<App reload={reload} />);
  await settle();
  served = async () => new Response("Bad Gateway", { status: 502 });
  await act(async () => {
    await vi.advanceTimersByTimeAsync(CHECK_EVERY_MS);
  });

  expect(reload).not.toHaveBeenCalled();
  expect(screen.queryByText("A new version is ready.")).toBeNull();

  served = async () => Response.json({ version: "v2" });
  await act(async () => {
    await vi.advanceTimersByTimeAsync(CHECK_EVERY_MS);
  });
  expect(reload).toHaveBeenCalledTimes(1);
});
