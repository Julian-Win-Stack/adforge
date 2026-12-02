type Stretch = { text: string; start: number; bold: boolean };

// Tags are still text. Treat each tag as one token so its attributes stay literal too.
const tokens =
  /<!--[^\r\n]*?-->|<\/?[A-Za-z](?:[^<>"'\r\n]|"[^"\r\n]*"|'[^'\r\n]*')*>|\*+|[\r\n\u2028\u2029]/g;

/** Split only paired double stars on one line. Starts are offsets in the stored text. */
export function splitAgentBold(text: string): Stretch[] {
  const stretches: Stretch[] = [];
  let plainStart = 0;
  let opening: number | null = null;

  for (const { 0: token, index } of text.matchAll(tokens)) {
    if (token !== "**") {
      if (token[0] !== "*" && token[0] !== "<") opening = null;
      continue;
    }

    // A delimiter opens next to a word on its right and closes next to a word on
    // its left. A stray "** and " must not take the opening of the next name.
    if (opening !== null && /\S/.test(text[index - 1] ?? "")) {
      const boldStart = opening + 2;
      if (opening > plainStart) {
        stretches.push({ text: text.slice(plainStart, opening), start: plainStart, bold: false });
      }
      stretches.push({ text: text.slice(boldStart, index), start: boldStart, bold: true });
      plainStart = index + 2;
      opening = null;
      continue;
    }
    if (/\S/.test(text[index + 2] ?? "")) {
      opening = index;
    }
  }

  if (plainStart < text.length) {
    stretches.push({ text: text.slice(plainStart), start: plainStart, bold: false });
  }
  return stretches;
}
