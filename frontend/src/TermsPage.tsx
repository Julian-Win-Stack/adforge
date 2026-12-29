import { useEffect, useState, type ReactNode } from "react";
import { me, readTerms } from "./api";
import { startDoorRecording, startRecording } from "./pageSeen";

/** Whether the page was opened at `/terms`: the Terms are for anyone, signed in or not. */
export function termsInPath(): boolean {
  return /^\/terms\/?$/.test(window.location.pathname);
}

type TermsBlock = { kind: "title" | "section" | "paragraph"; text: string };

/** The Terms' simple Markdown: `#` a title, `##` a section, anything else a paragraph.
 * Paragraphs are split by blank lines. */
export function termsBlocks(text: string): TermsBlock[] {
  return text
    .replace(/\r\n/g, "\n")
    .split(/\n{2,}/)
    .map((block) => block.trim())
    .filter(Boolean)
    .flatMap((block): TermsBlock[] => {
      const [first, ...rest] = block.split("\n");
      const heading = first.match(/^(#{1,6})\s+(.*)$/);
      const after = rest.join(" ").trim();
      if (!heading) return [{ kind: "paragraph", text: block.replace(/\n/g, " ") }];
      const kind = heading[1].length === 1 ? "title" : "section";
      return after
        ? [
            { kind, text: heading[2] },
            { kind: "paragraph", text: after },
          ]
        : [{ kind, text: heading[2] }];
    });
}

/** `**bold**` drawn bold; everything else as written. */
function withBold(text: string): ReactNode[] {
  return text
    .split(/(\*\*[^*]+\*\*)/)
    .map((piece, index) =>
      piece.startsWith("**") && piece.endsWith("**") && piece.length > 4 ? (
        <strong key={index}>{piece.slice(2, -2)}</strong>
      ) : (
        piece
      ),
    );
}

function updatedOn(iso: string): string {
  return new Date(iso).toLocaleDateString("en-US", {
    year: "numeric",
    month: "long",
    day: "numeric",
    timeZone: "UTC",
  });
}

/** The public Terms page (spec #1544): the newest Terms text staff saved, as reading text. */
export function TermsPage() {
  // undefined while asking, null when the server couldn't be reached.
  const [terms, setTerms] = useState<{ text: string; updated_at: string } | null | undefined>(
    undefined,
  );

  useEffect(() => {
    document.title = "Terms";
    let stale = false;
    readTerms(new URLSearchParams(window.location.search).get("price"))
      .then((found) => {
        if (!stale) setTerms(found);
      })
      .catch(() => {
        if (!stale) setTerms(null);
      });
    return () => {
      stale = true;
    };
  }, []);

  // What a reader does here is recorded as in the app, or as before sign-in when nobody is
  // signed in (spec #2138); never what staff do.
  useEffect(() => {
    let stop: (() => void) | null = null;
    let gone = false;
    me()
      .then((who) => {
        if (gone || who?.is_staff) return;
        if (who === null) stop = startDoorRecording();
        else if (who.records_activity) stop = startRecording(who.email);
      })
      .catch(() => undefined);
    return () => {
      gone = true;
      stop?.();
    };
  }, []);

  const blocks = terms ? termsBlocks(terms.text) : [];
  const title = blocks.find((block) => block.kind === "title");
  return (
    <main className="terms-page" data-area="Terms page">
      {terms === undefined ? (
        <p className="terms-said" role="status">
          Opening the Terms...
        </p>
      ) : terms === null ? (
        <p className="terms-said" role="alert">
          Couldn't open the Terms. Reload the page to try again.
        </p>
      ) : (
        <article className="terms-text">
          <h1>{title ? withBold(title.text) : "Terms"}</h1>
          <p className="terms-updated">Last updated {updatedOn(terms.updated_at)}</p>
          {blocks
            .filter((block) => block !== title)
            .map((block, index) =>
              block.kind === "paragraph" ? (
                <p key={index}>{withBold(block.text)}</p>
              ) : (
                <h2 key={index}>{withBold(block.text)}</h2>
              ),
            )}
        </article>
      )}
    </main>
  );
}
