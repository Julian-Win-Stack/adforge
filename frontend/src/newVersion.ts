// Moving an open tab to the new app after a deploy (issue #1581). Each build stamps its own
// version into the bundle and into /version.json beside index.html. An open tab asks for that
// file every few minutes and whenever it is shown again; when the served version differs, it
// reloads by itself at a safe moment: no send or upload on its way, no video playing, and
// nothing typed, picked or marked that hasn't been sent. Until then a small bar offers a Reload button.
import { useEffect, useLayoutEffect, useState } from "react";

declare const __APP_VERSION__: string;

/** This build's version, as `vite.config.ts` stamped it. */
export const APP_VERSION: string = typeof __APP_VERSION__ === "string" ? __APP_VERSION__ : "dev";

/** How often an open tab asks whether a new version is served. */
export const CHECK_EVERY_MS = 5 * 60 * 1000;

/** The version a tab last reloaded itself for, kept across that reload: a tab that comes back
 * still on an older version (a deploy half done) doesn't reload again for the same one. */
const RELOADED_FOR = "adforge.reloadedFor";

/** The chat open when the tab reloaded itself, kept across that reload in this tab only. */
const CHAT_LEFT = "adforge.chatLeft";

type OpenChat = { chat: string; email: string };

let openChat: OpenChat | null = null;
let sending = 0;
const holds = new Set<symbol>();
const listeners = new Set<() => void>();

function changed() {
  listeners.forEach((listener) => listener());
}

/** Whether a video on the page is playing: a reload would cut it off mid-play. */
function videoPlaying(): boolean {
  return Array.from(document.querySelectorAll("video")).some(
    (video) => !video.paused && !video.ended,
  );
}

/** Whether nothing would be lost or cut off by reloading now. */
export function safeToReload(): boolean {
  return sending === 0 && holds.size === 0 && !videoPlaying();
}

/** Calls `listener` whenever a send starts or ends or a box gains or loses unsent work. */
export function onSafetyChange(listener: () => void): () => void {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

/** Counts a request that carries a body (a send, an upload) as on its way until it ends. */
export async function whileSending<T>(work: () => Promise<T>): Promise<T> {
  sending += 1;
  changed();
  try {
    return await work();
  } finally {
    sending -= 1;
    changed();
  }
}

/** Keeps the tab from reloading by itself while `unsent` is true: a box holds typed words,
 * picked photos or marks that would be lost. */
export function useUnsentWork(unsent: boolean) {
  useEffect(() => {
    if (!unsent) return;
    const hold = Symbol("unsent");
    holds.add(hold);
    changed();
    return () => {
      holds.delete(hold);
      changed();
    };
  }, [unsent]);
}

/** Tells which chat is open, and in whose app, for `reloadFor` to leave for the page it loads.
 * A layout effect, so it is known before the last chat's message box lets go of its typed words
 * (`useUnsentWork`): that alone can start the reload. */
export function useOpenChat(chat: string | null, email: string | undefined) {
  useLayoutEffect(() => {
    if (chat === null || email === undefined) return;
    openChat = { chat, email };
    return () => {
      openChat = null;
    };
  }, [chat, email]);
}

/** The chat left open when this tab reloaded itself for a new version, for `email` to have
 * again, or null. It is given once: whoever asks first, it is forgotten, so nobody gets another
 * person's chat and the tab's next load opens as usual. */
export function takeChatLeft(email: string): string | null {
  try {
    const left = sessionStorage.getItem(CHAT_LEFT);
    sessionStorage.removeItem(CHAT_LEFT);
    if (left === null) return null;
    const { chat, email: whose } = JSON.parse(left) as OpenChat;
    return whose === email ? chat : null;
  } catch {
    return null;
  }
}

/** The version the server serves now, or null when it couldn't be read (a restart during a
 * deploy): that check is skipped and the next one tries again. */
export async function servedVersion(): Promise<string | null> {
  try {
    const response = await fetch("/version.json", { cache: "no-store" });
    if (!response.ok) return null;
    const body: unknown = await response.json();
    if (typeof body === "object" && body !== null && "version" in body) {
      const version = (body as { version: unknown }).version;
      return typeof version === "string" && version !== "" ? version : null;
    }
    return null;
  } catch {
    return null;
  }
}

function reloadedFor(): string | null {
  try {
    return sessionStorage.getItem(RELOADED_FOR);
  } catch {
    return null;
  }
}

function reloadPage() {
  window.location.reload();
}

/** Reloads the tab, noting the version it went for and the chat that is open. The address
 * says nothing about the chat, so the page that loads opens it from that note
 * (`takeChatLeft`). A reload the person does themselves leaves no note. */
export function reloadFor(version: string, reload: () => void = reloadPage) {
  try {
    sessionStorage.setItem(RELOADED_FOR, version);
    if (openChat !== null) sessionStorage.setItem(CHAT_LEFT, JSON.stringify(openChat));
  } catch {
    // No session storage: the tab still reloads; only the loop guard and the chat are lost.
  }
  reload();
}

/** Watches for a new version and reloads by itself when it is safe. Returns the newer
 * version waiting (shown as the bar) or null. */
export function useNewVersion(
  current: string = APP_VERSION,
  reload: () => void = reloadPage,
): string | null {
  const [newer, setNewer] = useState<string | null>(null);

  useEffect(() => {
    let stopped = false;
    async function check() {
      const served = await servedVersion();
      if (stopped || served === null) return;
      setNewer(served === current ? null : served);
    }
    void check();
    const timer = window.setInterval(() => void check(), CHECK_EVERY_MS);
    const onShown = () => {
      if (document.visibilityState === "visible") void check();
    };
    document.addEventListener("visibilitychange", onShown);
    return () => {
      stopped = true;
      window.clearInterval(timer);
      document.removeEventListener("visibilitychange", onShown);
    };
  }, [current]);

  useEffect(() => {
    if (newer === null || reloadedFor() === newer) return;
    let went = false;
    const tryNow = () => {
      if (went || !safeToReload()) return;
      went = true;
      reloadFor(newer, reload);
    };
    tryNow();
    const stop = onSafetyChange(tryNow);
    // A video that stops or ends may make it safe. Media events don't bubble, so listen on
    // the way down.
    document.addEventListener("pause", tryNow, true);
    document.addEventListener("ended", tryNow, true);
    return () => {
      stop();
      document.removeEventListener("pause", tryNow, true);
      document.removeEventListener("ended", tryNow, true);
    };
  }, [newer, reload]);

  return newer;
}
