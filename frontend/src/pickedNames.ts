/** The names of the files a person picks, drops or pastes. The page shows them, and the server
 * says them back in a refusal, but none may leave the browser in a record (spec #2138): they go
 * as "a file". */

const FILE_NAME = /.\.[a-z0-9]{2,5}$/i;
const names = new Set<string>();

/** Notes the names of the files in an event of a file box, a drop or a paste. */
export function noteNames(event: Event) {
  const files =
    (event.target instanceof HTMLInputElement && event.target.files) ||
    (event as DragEvent).dataTransfer?.files ||
    (event as ClipboardEvent).clipboardData?.files;
  for (const { name } of files ?? []) {
    if (FILE_NAME.test(name)) names.add(name);
  }
}

export const NAMING_EVENTS = ["input", "change", "drop", "paste"] as const;

/** `words` with every such name as "a file". With `json`, a name is looked for as it stands inside
 * JSON. */
export function withoutNames(words: string, { json = false } = {}): string {
  for (const name of names) {
    words = words.replaceAll(json ? JSON.stringify(name).slice(1, -1) : name, "a file");
  }
  return words;
}

export function forgetNames() {
  names.clear();
}
