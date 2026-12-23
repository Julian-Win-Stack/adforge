import type { MouseEvent, ReactNode } from "react";

/** The way to a chat from staff's Activity: a plain press opens it here, a press with a key
 * held in a new tab. */
export function ChatLink({
  id,
  className = "tap-area",
  label,
  onOpen,
  children,
}: {
  id: string;
  className?: string;
  /** Its name, where the words alone don't say which chat. */
  label?: string;
  onOpen: (sessionId: string) => void;
  children: ReactNode;
}) {
  function press(event: MouseEvent<HTMLAnchorElement>) {
    if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
    event.preventDefault();
    onOpen(id);
  }
  return (
    <a className={className} href={`/chats/${id}`} aria-label={label} onClick={press}>
      {children}
    </a>
  );
}
