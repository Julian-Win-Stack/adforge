import { act, renderHook } from "@testing-library/react";
import { afterEach, expect, test, vi } from "vitest";
import { useFixPointer } from "./fixPointer";

// The pointer at Mark a fix (ticket #1807): when the page asks the server again.

afterEach(() => {
  vi.unstubAllGlobals();
});

function server(answers: Record<string, number[]>) {
  const asked: string[] = [];
  vi.stubGlobal("fetch", async (url: string) => {
    const path = new URL(url, "http://test").pathname;
    asked.push(path);
    const session = path.split("/")[3];
    return Response.json({ ads: answers[session] ?? [] });
  });
  return asked;
}

test("a newly finished ad makes the page ask again", async () => {
  const answers: Record<string, number[]> = { one: [] };
  const asked = server(answers);
  const { result, rerender } = renderHook(
    (finished: number[]) => useFixPointer({ sessionId: "one", asks: true, finished }),
    { initialProps: [1] },
  );
  await act(async () => {});
  expect(asked).toHaveLength(1);
  expect(result.current.shows(1)).toBe(false);

  answers.one = [1, 2];
  rerender([1, 2]);
  await act(async () => {});
  expect(asked).toHaveLength(2);
  expect(result.current.shows(2)).toBe(true);
});

test("another chat starts from nothing and keeps none of the last chat's ends", async () => {
  server({ one: [1], two: [1] });
  const { result, rerender } = renderHook(
    (sessionId: string) => useFixPointer({ sessionId, asks: true, finished: [1] }),
    { initialProps: "one" },
  );
  await act(async () => {});
  expect(result.current.shows(1)).toBe(true);
  act(() => result.current.end(1, "closed"));
  expect(result.current.shows(1)).toBe(false);

  rerender("two");
  expect(result.current.shows(1)).toBe(false);
  await act(async () => {});
  expect(result.current.shows(1)).toBe(true);
});
