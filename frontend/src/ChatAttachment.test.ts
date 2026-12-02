import { expect, test } from "vitest";
import type { Attachment, Message } from "./api";
import { attachmentLabel } from "./ChatAttachment";

function message(attachments: Attachment[], more: Partial<Message> = {}): Message {
  return {
    seq: 1,
    role: "agent",
    level: "",
    text: "",
    created_at: "2026-10-18T10:00:00Z",
    attachments,
    step: null,
    suggested_note: null,
    ...more,
  };
}

const picture: Attachment = {
  position: 1,
  kind: "picture",
  url: "/media/s3.png",
  scene: 3,
  version: "v1 Draw a vertical chest-level shot",
  ad: 1,
};
const clip: Attachment = { ...picture, kind: "video", url: "/media/s3.mp4" };

test("a scene's picture and clip are named by scene and kind, never by version", () => {
  expect(attachmentLabel(message([picture]), picture, 0, false)).toBe("Scene 3 picture");
  expect(attachmentLabel(message([clip]), clip, 0, false)).toBe("Scene 3 clip");
});

test("in a chat with several ads the caption names the ad", () => {
  expect(attachmentLabel(message([picture]), picture, 0, true)).toBe("Ad 1 · Scene 3 picture");
  expect(attachmentLabel(message([clip]), { ...clip, ad: 2 }, 0, true)).toBe("Ad 2 · Scene 3 clip");
});

test("a photo sent with a scene's note keeps its scene caption", () => {
  const photo: Attachment = { ...picture, scene: null, note_scene: 3, version: "" };
  expect(attachmentLabel(message([photo], { role: "user" }), photo, 0, false)).toBe("Scene 3");
});

test("the old and new clip of a failed fix check are told apart", () => {
  const old: Attachment = { ...clip, scene: null, version: "" };
  const fixed: Attachment = { ...old, position: 2 };
  const notice = message([old, fixed], {
    role: "notice",
    suggested_note: { scene: 3, text: "he doesn't scrub" },
  });
  expect(attachmentLabel(notice, old, 0, false)).toBe("Scene 3 · old");
  expect(attachmentLabel(notice, fixed, 1, false)).toBe("Scene 3 · new");
});

test("any other file has no caption", () => {
  const other: Attachment = { ...picture, scene: null, version: "" };
  expect(attachmentLabel(message([other]), other, 0, false)).toBeNull();
});
