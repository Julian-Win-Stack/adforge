import type { KeyboardEvent } from "react";
import { isTouchScreen } from "./touchScreen";

/** Whether Enter in a multi-line text box acts on what was typed (sends, adds a note or fix,
 * moves on) rather than starting a new line. Shift+Enter always starts a line. A phone keyboard
 * has no Shift, so on a touch screen Return always starts a line and the button beside the box
 * acts. The Enter that confirms typed characters never acts (Safari sends it as keyCode 229). */
export function enterActs(event: KeyboardEvent<HTMLTextAreaElement>): boolean {
  if (event.key !== "Enter" || event.shiftKey) return false;
  if (event.nativeEvent.isComposing || event.keyCode === 229) return false;
  return !isTouchScreen();
}
