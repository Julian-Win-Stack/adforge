import { splitAgentBold } from "./agentBold";

export function AgentProse({ text }: { text: string }) {
  const stretches = splitAgentBold(text);
  return (
    <p className="prose" data-passage-text={text}>
      {stretches.some(({ bold }) => bold)
        ? stretches.map(({ text: words, start, bold }) => {
            const Part = bold ? "strong" : "span";
            return (
              <Part key={start} data-passage-start={start}>
                {words}
              </Part>
            );
          })
        : text}
    </p>
  );
}
