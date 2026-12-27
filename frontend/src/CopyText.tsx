import { useEffect, useState } from "react";
import { SHOWN_MS, writeWhenReady } from "./CopyAdLinks";

/** A small button that copies a text, made at the press, and says that it did. */
export function CopyText({ words, text }: { words: string; text: () => Promise<string> }) {
  const [shown, setShown] = useState<string | null>(null);

  useEffect(() => {
    if (shown === null) return;
    const back = window.setTimeout(() => setShown(null), SHOWN_MS);
    return () => window.clearTimeout(back);
  }, [shown]);

  async function copy() {
    try {
      await writeWhenReady(text());
      setShown("Copied");
    } catch {
      setShown("Couldn't copy");
    }
  }

  return (
    <button type="button" className="text-button tap-area" onClick={() => void copy()}>
      <span aria-live="polite">{shown ?? words}</span>
    </button>
  );
}
