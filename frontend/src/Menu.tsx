import { createPortal } from "react-dom";
import { useEffect, useLayoutEffect, useRef, useState, type ReactNode } from "react";
import type { StatusTone } from "./api";

/** One choice in a menu. A `radio` one is a pick among several, as the folder a chat is
 * in; a `check` one is ticked on or off and leaves the menu open, so several can be ticked;
 * a `submenu` shows its own choices in the same menu, with a way back; the rest are
 * plain actions. A `disabled` action shows but does nothing, as while it is already running. */
export type MenuChoice =
  | {
      kind: "item";
      label: string;
      onPick: () => void;
      icon?: ReactNode;
      danger?: boolean;
      disabled?: boolean;
    }
  | {
      kind: "radio";
      label: string;
      checked: boolean;
      onPick: () => void;
      icon?: ReactNode;
      /** A coloured choice, as staff's statuses. */
      tone?: StatusTone;
    }
  | {
      kind: "check";
      label: string;
      checked: boolean;
      onPick: () => void;
      icon?: ReactNode;
      /** A coloured choice, as staff's statuses. */
      tone?: StatusTone;
    }
  | { kind: "submenu"; label: string; choices: MenuChoice[] }
  | { kind: "separator" }
  | { kind: "heading"; label: string };

/** A small menu that opens under the button that opened it, or above it where the window
 * runs out. It sits over the page, so a scrolling sidebar never cuts it off. Picking a
 * choice, Escape, a click elsewhere or scrolling closes it; Escape gives focus back. Arrow
 * keys move between choices; Right opens a submenu and Left, or its Back, leaves it. */
export function Menu({
  anchor,
  label,
  choices,
  align = "right",
  onClose,
}: {
  anchor: HTMLElement;
  label: string;
  choices: MenuChoice[];
  /** Which of the button's edges the menu lines up with. */
  align?: "left" | "right";
  onClose: () => void;
}) {
  const menu = useRef<HTMLDivElement>(null);
  const [place, setPlace] = useState<{ top: number; left: number } | null>(null);
  /** The submenu being shown, by its label, or null for the main list. */
  const [inside, setInside] = useState<string | null>(null);
  const submenu = choices.find(
    (choice): choice is Extract<MenuChoice, { kind: "submenu" }> =>
      choice.kind === "submenu" && choice.label === inside,
  );
  const shownChoices = submenu?.choices ?? choices;

  // Placed again whenever its entries change, so a longer list still fits the window.
  const entries = shownChoices.length;
  useLayoutEffect(() => {
    const at = anchor.getBoundingClientRect();
    const height = menu.current?.offsetHeight ?? 0;
    const width = menu.current?.offsetWidth ?? 0;
    const below = at.bottom + 4;
    const top = below + height > window.innerHeight - 8 ? Math.max(8, at.top - height - 4) : below;
    const start = align === "left" ? at.left : at.right - width;
    const left = Math.max(8, Math.min(start, window.innerWidth - width - 8));
    setPlace({ top, left });
  }, [anchor, align, inside, entries]);

  // Once it shows, since a hidden menu can't take focus. In a submenu, its first choice
  // after Back; back in the main list, the submenu's own entry.
  const shown = place !== null;
  const cameFrom = useRef<string | null>(null);
  useEffect(() => {
    if (!shown) return;
    const items = [...(menu.current?.querySelectorAll<HTMLElement>("[role^=menuitem]") ?? [])];
    const back = cameFrom.current;
    const target =
      inside !== null
        ? (items[1] ?? items[0])
        : (items.find((item) => back !== null && item.dataset.submenu === back) ?? items[0]);
    target?.focus();
  }, [shown, inside]);

  function enter(submenuLabel: string | null) {
    cameFrom.current = inside;
    setInside(submenuLabel);
  }

  useEffect(() => {
    function away(event: MouseEvent) {
      const target = event.target as Node;
      if (!menu.current?.contains(target) && !anchor.contains(target)) onClose();
    }
    // Only a scroll that moves the button closes it: the chat scrolling as messages
    // arrive leaves the button, and so the menu, where they were.
    function scrolled(event: Event) {
      const scroller = event.target;
      if (scroller instanceof Node && scroller.contains(anchor)) onClose();
    }
    document.addEventListener("mousedown", away);
    window.addEventListener("scroll", scrolled, true);
    window.addEventListener("resize", onClose);
    return () => {
      document.removeEventListener("mousedown", away);
      window.removeEventListener("scroll", scrolled, true);
      window.removeEventListener("resize", onClose);
    };
  }, [anchor, onClose]);

  function keys(event: React.KeyboardEvent) {
    if (event.key === "Escape") {
      event.preventDefault();
      // The dialog the menu was opened in stays open.
      event.stopPropagation();
      onClose();
      anchor.focus();
      return;
    }
    const focused = document.activeElement as HTMLElement | null;
    if (event.key === "ArrowRight" && focused?.dataset.submenu) {
      event.preventDefault();
      enter(focused.dataset.submenu);
      return;
    }
    if (event.key === "ArrowLeft" && inside !== null) {
      event.preventDefault();
      enter(null);
      return;
    }
    if (event.key !== "ArrowDown" && event.key !== "ArrowUp") return;
    event.preventDefault();
    const items = [...(menu.current?.querySelectorAll<HTMLElement>("[role^=menuitem]") ?? [])];
    const at = items.indexOf(focused as HTMLElement);
    const step = event.key === "ArrowDown" ? 1 : -1;
    items[(at + step + items.length) % items.length]?.focus();
  }

  return createPortal(
    <div
      ref={menu}
      role="menu"
      aria-label={submenu ? submenu.label : label}
      data-area="Menu"
      className="menu"
      style={place ? { top: place.top, left: place.left } : { visibility: "hidden" }}
      onKeyDown={keys}
    >
      {submenu && (
        <button
          type="button"
          tabIndex={-1}
          role="menuitem"
          className="menu-item menu-back"
          onClick={() => enter(null)}
        >
          <span className="menu-label">Back</span>
        </button>
      )}
      {shownChoices.map((choice, i) => {
        if (choice.kind === "separator") return <div key={i} role="separator" />;
        if (choice.kind === "heading") {
          return (
            <div key={i} className="menu-heading" aria-hidden>
              {choice.label}
            </div>
          );
        }
        if (choice.kind === "submenu") {
          return (
            <button
              key={i}
              type="button"
              tabIndex={-1}
              role="menuitem"
              aria-haspopup="menu"
              data-submenu={choice.label}
              className="menu-item"
              onClick={() => enter(choice.label)}
            >
              <span className="menu-label">{choice.label}</span>
            </button>
          );
        }
        const disabled = choice.kind === "item" && choice.disabled === true;
        const pick = () => {
          if (disabled) return;
          if (choice.kind !== "check") onClose();
          choice.onPick();
        };
        const tickable = choice.kind === "radio" || choice.kind === "check" ? choice : null;
        return (
          <button
            key={i}
            type="button"
            tabIndex={-1}
            className={`menu-item${choice.kind === "item" && choice.danger ? " danger" : ""}`}
            data-tone={tickable?.tone}
            {...(choice.kind === "radio"
              ? { role: "menuitemradio", "aria-checked": choice.checked }
              : choice.kind === "check"
                ? { role: "menuitemcheckbox", "aria-checked": choice.checked }
                : { role: "menuitem", "aria-disabled": disabled || undefined })}
            onClick={pick}
          >
            {choice.icon && <span className="menu-icon">{choice.icon}</span>}
            <span className="menu-label">{choice.label}</span>
            {tickable?.checked && (
              <span className="menu-check" aria-hidden>
                ✓
              </span>
            )}
          </button>
        );
      })}
    </div>,
    document.body,
  );
}
