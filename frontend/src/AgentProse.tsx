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

function Runs({ runs, marks }: { runs: Run[]; marks: Marks | null }) {
  return runs.map((run) => {
    const pieces = marks?.pieces.get(run.start);
    const plain = !pieces || (pieces.length === 1 && !pieces[0].marked && !pieces[0].badges.length);
    if (!marks || plain) return <Words key={run.start} run={run} />;
    return (
      <MarkedStretch
        key={run.start}
        pieces={pieces}
        picks={marks.picks}
        draw={({ start, end }) => <Words run={run} from={start} to={end} />}
      />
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
