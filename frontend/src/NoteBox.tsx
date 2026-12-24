import { useState } from "react";

/** Where staff tell AdForge what an email to one shop should say. Grows with its words; Enter
 * sends them, and they stay in the box when that didn't work. */
export function NoteBox({
  label,
  hint,
  button,
  disabled = false,
  onTyped,
  onSend,
}: {
  label: string;
  /** Shown while the box is empty. */
  hint: string;
  button: string;
  disabled?: boolean;
  /** Whether it holds words that would be lost. */
  onTyped?: (typed: boolean) => void;
  /** Resolves to whether the words were taken. */
  onSend: (text: string) => Promise<boolean>;
}) {
  const [text, setText] = useState("");
  const [busy, setBusy] = useState(false);
  const empty = text.trim() === "";

  function write(words: string) {
    setText(words);
    onTyped?.(words.trim() !== "");
  }

  async function send() {
    if (empty || busy || disabled) return;
    setBusy(true);
    const taken = await onSend(text);
    setBusy(false);
    if (taken) write("");
  }

  return (
    <form
      className="shop-note-box"
      onSubmit={(event) => {
        event.preventDefault();
        void send();
      }}
    >
      <div className="shop-words">
        <div className="shop-words-shown" data-hint={text === "" || undefined} aria-hidden="true">
          {text || hint}
          {"\n"}
        </div>
        <textarea
          aria-label={label}
          placeholder={hint}
          value={text}
          readOnly={busy}
          onChange={(event) => write(event.target.value)}
          onKeyDown={(event) => {
            if (event.key !== "Enter" || event.shiftKey || event.nativeEvent.isComposing) return;
            event.preventDefault();
            void send();
          }}
        />
      </div>
      <button
        type="submit"
        className="text-button outlined tap-area"
        disabled={empty || busy || disabled}
      >
        {button}
      </button>
    </form>
  );
}
