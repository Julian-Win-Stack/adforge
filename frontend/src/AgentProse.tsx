import { Fragment, type ReactNode } from "react";
import { agentBlocks, type Block, type Run } from "./agentText";
import { markedPieces, MarkedStretch, usePicksIn, type Piece } from "./Passages";

type Marks = { pieces: Map<number, Piece[]>; picks: ReturnType<typeof usePicksIn> };

function Words({
  run: { text, start, bold, italic },
  from = start,
  to = start + text.length,
}: {
  run: Run;
  from?: number;
  to?: number;
}) {
  const words = text.slice(from - start, to - start);
  // Only the innermost element carries its start, so the drawn words are counted once.
  if (bold && italic) {
    return (
      <strong>
        <em data-passage-start={from}>{words}</em>
      </strong>
    );
  }
  const Part = bold ? "strong" : italic ? "em" : "span";
  return <Part data-passage-start={from}>{words}</Part>;
}

function WebLink({ href, children }: { href: string; children: ReactNode }) {
  return (
    <a href={href} target="_blank" rel="noreferrer">
      {children}
    </a>
  );
}

function Runs({ runs, marks }: { runs: Run[]; marks: Marks | null }) {
  function draw(run: Run, splitAtReplies: boolean) {
    const words = (from?: number, to?: number) => {
      const part = <Words run={run} from={from} to={to} />;
      return splitAtReplies && run.link ? <WebLink href={run.link.href}>{part}</WebLink> : part;
    };
    const pieces = marks?.pieces.get(run.start);
    const plain = !pieces || (pieces.length === 1 && !pieces[0].marked && !pieces[0].badges.length);
    if (!marks || plain) return <Fragment key={run.start}>{words()}</Fragment>;
    return (
      <MarkedStretch
        key={run.start}
        pieces={pieces}
        picks={marks.picks}
        draw={({ start, end }) => words(start, end)}
      />
    );
  }

  const groups: Run[][] = [];
  for (const run of runs) {
    const previous = groups.at(-1);
    if (previous && previous[0].link === run.link) previous.push(run);
    else groups.push([run]);
  }
  return groups.map((group) => {
    const { link, start } = group[0];
    // Keep reply buttons alongside the linked words when a reply ends within a link.
    const splitAtReplies =
      Boolean(link) &&
      group.some((run) => marks?.pieces.get(run.start)?.some((piece) => piece.badges.length));
    const words = group.map((run) => draw(run, splitAtReplies));
    return link && !splitAtReplies ? (
      <WebLink key={start} href={link.href}>
        {words}
      </WebLink>
    ) : (
      words
    );
  });
}

function allRuns(blocks: Block[]): Run[] {
  return blocks.flatMap((block) => {
    switch (block.kind) {
      case "list":
        return block.items.flat();
      case "table":
        return [...block.head, ...block.rows.flat()].flat();
      default:
        return block.runs;
    }
  });
}

/** The agent's words, drawn from the stored text. Tags and unknown marks stay text. */
export function AgentProse({ text, message }: { text: string; message?: number }) {
  const picks = usePicksIn(text, message);
  const blocks = agentBlocks(text);
  let marks: Marks | null = null;
  if (picks.length) {
    const runs = allRuns(blocks);
    const stretches = runs.map(({ start, text }) => ({ start, end: start + text.length }));
    const cut = markedPieces(stretches, picks);
    marks = { picks, pieces: new Map(runs.map((run, index) => [run.start, cut[index]])) };
  }
  return (
    <div className="prose" data-passage-text={text}>
      {blocks.map((block, index) => {
        switch (block.kind) {
          case "paragraph":
            return (
              <p key={index}>
                <Runs runs={block.runs} marks={marks} />
              </p>
            );
          case "heading":
            return (
              <p key={index} className="prose-heading">
                <Runs runs={block.runs} marks={marks} />
              </p>
            );
          case "list": {
            const items = block.items.map((runs, item) => (
              <li key={item}>
                <Runs runs={runs} marks={marks} />
              </li>
            ));
            return block.ordered ? (
              <ol key={index} start={block.first}>
                {items}
              </ol>
            ) : (
              <ul key={index}>{items}</ul>
            );
          }
          case "table":
            return (
              <div key={index} className="prose-table">
                <table>
                  <thead>
                    <tr>
                      {block.head.map((cell, column) => (
                        <th key={column} scope="col">
                          <Runs runs={cell} marks={marks} />
                        </th>
                      ))}
                    </tr>
                  </thead>
                  <tbody>
                    {block.rows.map((row, number) => (
                      <tr key={number}>
                        {row.map((cell, column) => (
                          <td key={column}>
                            <Runs runs={cell} marks={marks} />
                          </td>
                        ))}
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            );
        }
      })}
    </div>
  );
}
