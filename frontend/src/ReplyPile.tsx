import { useState } from "react";
import { ApiError, type StatusTone } from "./api";
import { ChevronIcon } from "./icons";
import { Menu, type MenuChoice } from "./Menu";
import { movePile, type Pile } from "./outreachApi";

const PILES: Record<Pile, { name: string; tone: StatusTone }> = {
  not_sorted: { name: "Not sorted yet", tone: "grey" },
  yes: { name: "Clear yes", tone: "green" },
  no: { name: "No", tone: "pink" },
  machine: { name: "Machine reply", tone: "grey" },
  other: { name: "Anything else", tone: "blue" },
};
const CHOICES: Pile[] = ["yes", "no", "machine", "other"];

/** Staff only (ticket #2019): what a shop's reply was sorted into, and moving a wrongly
 * sorted one. Moving sends nothing. */
export function ReplyPile({
  shop,
  reply,
  neverWrite,
  bare = false,
  onMoved,
}: {
  shop: string;
  reply: { id: number; pile: Pile };
  neverWrite: boolean;
  /** Without "Their reply" before it, where the place says so. */
  bare?: boolean;
  onMoved: () => void;
}) {
  // Shown as moved until the list says so too.
  const [moved, setMoved] = useState<{ from: Pile; to: Pile } | null>(null);
  const pile = moved?.from === reply.pile ? moved.to : reply.pile;
  /** The button, while its menu is open. */
  const [anchor, setAnchor] = useState<HTMLButtonElement | null>(null);
  const [error, setError] = useState<string | null>(null);

  async function move(to: Pile) {
    if (to === pile) return;
    setMoved({ from: reply.pile, to });
    setError(null);
    try {
      await movePile(reply.id, to);
      onMoved();
    } catch (e) {
      setMoved(null);
      setError(e instanceof ApiError ? e.message : "Couldn't move it. Try again.");
    }
  }

  const choices: MenuChoice[] = [
    { kind: "heading", label: "Move to (sends nothing)" },
    ...CHOICES.map((one): MenuChoice => ({
      kind: "radio",
      label: PILES[one].name,
      tone: PILES[one].tone,
      checked: one === pile,
      onPick: () => {
        anchor?.focus();
        void move(one);
      },
    })),
  ];
  return (
    <div className="reply-pile">
      {!bare && <span>Their reply</span>}
      <button
        type="button"
        className="reply-pile-name tap-area"
        data-tone={PILES[pile].tone}
        aria-label={`Reply from ${shop}: ${PILES[pile].name}`}
        aria-haspopup="menu"
        aria-expanded={anchor !== null}
        onClick={(event) => setAnchor(anchor ? null : event.currentTarget)}
      >
        {PILES[pile].name}
        <ChevronIcon size={12} />
      </button>
      {neverWrite && pile === reply.pile && <span>never written to again</span>}
      {error && <span role="alert">{error}</span>}
      {anchor && (
        <Menu
          anchor={anchor}
          label={`Reply from ${shop}`}
          choices={choices}
          align="left"
          onClose={() => setAnchor(null)}
        />
      )}
    </div>
  );
}
