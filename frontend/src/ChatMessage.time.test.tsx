import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, expect, test } from "vitest";
import { ChatMessage } from "./ChatMessage";
import type { Message } from "./api";

// Staff see exactly when each message was sent, under it; a shop's page has no such line.

afterEach(cleanup);

const MESSAGE: Message = {
  seq: 1,
  role: "user",
  level: "",
  text: "video",
  created_at: "2026-12-29T19:57:21.040Z",
  attachments: [],
  step: null,
  suggested_note: null,
};

function shown(showTime: boolean, message: Message = MESSAGE) {
  render(
    <ul>
      <ChatMessage
        message={message}
        sessionId="session-1"
        attachmentView={() => null}
        cardStates={new Map()}
        cardAnswers={new Map()}
        answerCard={async () => {}}
        changeCard={async () => {}}
        producerReadUpTo={null}
        pendingPastedPages={[]}
        taken={[]}
        onEdited={() => {}}
        onRefresh={() => {}}
        showTime={showTime}
      />
    </ul>,
  );
  return screen.getByRole("listitem").textContent;
}

test("staff see when a message was sent, and who wrote it when that was staff", () => {
  expect(shown(true)).toBe("videoTue Dec 29, 7:57:21 PM UTC");
  cleanup();
  expect(shown(true, { ...MESSAGE, written_by: "staff@example.com" })).toBe(
    "videoTue Dec 29, 7:57:21 PM UTC · written by staff@example.com",
  );
  cleanup();
  expect(shown(false)).toBe("video");
});
