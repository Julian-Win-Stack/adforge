/** A quiet line above or under a feedback question (ticket #2074): plain words, then maybe a
 * phrase that stands out. */
export type LineWords = readonly [plain: string, strong?: string];

/** What Julian says around the question: a line above it and one under it. */
export type AskWords = { lead: LineWords; under: LineWords };

export function QuestionLine({ words: [plain, strong] }: { words: LineWords }) {
  return (
    <p className="question-line">
      {plain}
      {strong && (
        <>
          {" "}
          <strong>{strong}</strong>
        </>
      )}
    </p>
  );
}
