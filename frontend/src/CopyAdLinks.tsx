import { useEffect, useState } from "react";
import { copyableAdLinks } from "./api";
import { CheckIcon, CopyIcon } from "./icons";

/** How long "Copied" or "Couldn't copy" stays before the button goes back. */
export const SHOWN_MS = 1500;

/** The copied text: "1 . link", one ad a line, in the order given (#1755). */
export function adLinksText(links: string[]): string {
  return links.map((link, index) => `${index + 1} . ${link}`).join("\n");
}

/** Puts the text on the clipboard. Safari allows a write only inside the click, so where
 * the browser takes a text still on its way, the write starts at once and waits for it. */
export async function writeWhenReady(text: Promise<string>): Promise<void> {
  if (typeof ClipboardItem !== "undefined" && navigator.clipboard.write) {
    const blob = text.then((ready) => new Blob([ready], { type: "text/plain" }));
    await navigator.clipboard.write([new ClipboardItem({ "text/plain": blob })]);
    return;
  }
  await navigator.clipboard.writeText(await text);
}

/** Staff's button on a chat's row that copies a share link to each ad's newest video, the
 * links anyone can open with no account (#1755). The links are made at the click, so they
 * are always the newest versions. */
export function CopyAdLinksButton({ sessionId }: { sessionId: string }) {
  const [shown, setShown] = useState<"copied" | "failed" | null>(null);

  useEffect(() => {
    if (shown === null) return;
    const back = window.setTimeout(() => setShown(null), SHOWN_MS);
    return () => window.clearTimeout(back);
  }, [shown]);

  async function copy() {
    try {
      const links = copyableAdLinks(sessionId).then((made) => {
        if (made.length === 0) throw new Error("No ad to copy");
        return adLinksText(made);
      });
      await writeWhenReady(links);
      setShown("copied");
    } catch {
      setShown("failed");
    }
  }

  const label =
    shown === "copied" ? "Copied" : shown === "failed" ? "Couldn't copy" : "Copy ad links";
  return (
    <button
      type="button"
      className="icon-button tap-area session-copy-links"
      aria-label={label}
      title={label}
      onClick={(event) => {
        event.stopPropagation();
        void copy();
      }}
    >
      {shown === "copied" ? <CheckIcon size={14} /> : <CopyIcon size={14} />}
    </button>
  );
}
