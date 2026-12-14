/** A phone or tablet: the main pointer is a finger. */
export function isTouchScreen(): boolean {
  return window.matchMedia?.("(pointer: coarse)").matches ?? false;
}
