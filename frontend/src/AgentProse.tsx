import { agentBlocks, type Run } from "./agentText";

function Runs({ runs }: { runs: Run[] }) {
  return runs.map(({ text, start, bold, italic }) => {
    // Only the innermost element carries its start, so the drawn words are counted once.
    if (bold && italic) {
      return (
        <strong key={start}>
          <em data-passage-start={start}>{text}</em>
        </strong>
      );
    }
    const Part = bold ? "strong" : italic ? "em" : "span";
    return (
      <Part key={start} data-passage-start={start}>
        {text}
      </Part>
    );
  });
}

/** The agent's words, drawn from the stored text. Tags and unknown marks stay text. */
export function AgentProse({ text }: { text: string }) {
  return (
    <div className="prose" data-passage-text={text}>
      {agentBlocks(text).map((block, index) => {
        switch (block.kind) {
          case "paragraph":
            return (
              <p key={index}>
                <Runs runs={block.runs} />
              </p>
            );
          case "heading":
            return (
              <p key={index} className="prose-heading">
                <Runs runs={block.runs} />
              </p>
            );
          case "list": {
            const items = block.items.map((runs, item) => (
              <li key={item}>
                <Runs runs={runs} />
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
                          <Runs runs={cell} />
                        </th>
                      ))}
                    </tr>
                  </thead>
                  <tbody>
                    {block.rows.map((row, number) => (
                      <tr key={number}>
                        {row.map((cell, column) => (
                          <td key={column}>
                            <Runs runs={cell} />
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
