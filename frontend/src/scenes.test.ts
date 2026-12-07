// @vitest-environment node
import { expect, test } from "vitest";
import type { Attachment, CardVersion, Message, SceneStep } from "./api";
import {
  noVersionPassed,
  notesMessage,
  noteWhere,
  notesInOrder,
  sceneCards,
  sceneNotes,
  suggestedNotes,
  versionOnShow,
} from "./scenes";
import { noteFiles } from "./sceneWork";
import { EMPTY_SENT_LIST, sentListFixture } from "./sentListFixture";

let seq = 0;

function message(attachments: Attachment[], step: SceneStep | null = null): Message {
  seq += 1;
  return {
    seq,
    role: "agent",
    level: "",
    text: "",
    created_at: "2026-10-11T10:00:00Z",
    attachments,
    step,
    suggested_note: null,
  };
}

function clip(scene: number | null, url: string): Attachment {
  return { position: 1, kind: "video", url, scene };
}

test("one card per scene with a clip, in scene order whatever order they came in", () => {
  const cards = sceneCards([
    message([clip(3, "/c3.mp4")]),
    message([clip(1, "/c1.mp4")]),
    message([clip(2, "/c2.mp4")]),
  ]);
  expect(cards.map((card) => [card.scene, card.clips.map((one) => one.file.url)])).toEqual([
    [1, ["/c1.mp4"]],
    [2, ["/c2.mp4"]],
    [3, ["/c3.mp4"]],
  ]);
});

function picture(scene: number | null, url: string): Attachment {
  return { position: 1, kind: "picture", url, scene };
}

test("a scene with only a starting picture gets a card with that picture and no clip", () => {
  const [card] = sceneCards([message([picture(2, "/p2.png")])]);
  expect(card).toMatchObject({ scene: 2, clips: [], picture: { url: "/p2.png" } });
});

test("a later clip and a later picture for a scene come after the earlier ones", () => {
  const [card] = sceneCards([
    message([picture(2, "/p2-a.png")]),
    message([clip(2, "/c2-a.mp4")]),
    message([picture(2, "/p2-b.png")]),
    message([clip(2, "/c2-b.mp4")]),
  ]);
  expect(card.clips.map((one) => [one.file.url, one.picture?.url])).toEqual([
    ["/c2-a.mp4", "/p2-a.png"],
    ["/c2-b.mp4", "/p2-b.png"],
  ]);
  expect(card.picture?.url).toBe("/p2-b.png");
});

test("the finished ad, the portrait, the voice and the owner's photos make no card", () => {
  const cards = sceneCards([
    message([
      picture(null, "/portrait.png"),
      { position: 2, kind: "sound", url: "/v.mp3", scene: null },
    ]),
    message([clip(null, "/ad.mp4")]),
    { ...message([picture(null, "/mine.png")]), role: "user" },
  ]);
  expect(cards).toEqual([]);
});

function notice(step: SceneStep): Message {
  return { ...message([], step), role: "notice", level: "info", text: "Making it." };
}

test("a scene's picture or clip that started is being made, and gets a card before anything lands", () => {
  const [card] = sceneCards([notice({ scene: 4, kind: "starting_picture", state: "started" })]);
  expect(card).toMatchObject({
    scene: 4,
    clips: [],
    picture: null,
    making: { kind: "starting_picture", remaking: false },
  });
});

test("a clip started for a scene that already has one is being remade, and the old clip stays", () => {
  const [card] = sceneCards([
    message([clip(1, "/c1-a.mp4")]),
    notice({ scene: 1, kind: "clip", state: "started" }),
  ]);
  expect(card.making).toEqual({ kind: "clip", remaking: true });
  expect(card.clips.map((one) => one.file.url)).toEqual(["/c1-a.mp4"]);
});

test("a starting picture started for a scene that already has one is being remade", () => {
  const [card] = sceneCards([
    message([picture(1, "/p1-a.png")]),
    notice({ scene: 1, kind: "starting_picture", state: "started" }),
  ]);
  expect(card.making).toEqual({ kind: "starting_picture", remaking: true });
});

test.each(["made", "not_made"] as const)(
  "a scene's picture or clip ending %s is no longer being made",
  (state) => {
    const [card] = sceneCards([
      notice({ scene: 1, kind: "clip", state: "started" }),
      state === "made"
        ? message([clip(1, "/c1.mp4")], { scene: 1, kind: "clip", state })
        : { ...notice({ scene: 1, kind: "clip", state }), level: "problem" },
    ]);
    expect(card.making).toBeNull();
  },
);

test("the end of a scene's other step doesn't stop what is being made", () => {
  const [card] = sceneCards([
    notice({ scene: 1, kind: "clip", state: "started" }),
    notice({ scene: 1, kind: "starting_picture", state: "not_made" }),
  ]);
  expect(card.making).toEqual({ kind: "clip", remaking: false });
});

test("a scene whose last try ended with nothing made says which, until it starts again", () => {
  const failed = sceneCards([
    message([picture(1, "/p1.png")]),
    notice({ scene: 1, kind: "clip", state: "started" }),
    notice({ scene: 1, kind: "clip", state: "not_made" }),
  ]);
  expect(failed[0].failed).toBe("clip");

  const again = sceneCards([
    notice({ scene: 1, kind: "clip", state: "not_made" }),
    notice({ scene: 1, kind: "clip", state: "started" }),
  ]);
  expect(again[0].failed).toBeNull();

  const madeAfter = sceneCards([
    notice({ scene: 1, kind: "clip", state: "not_made" }),
    message([clip(1, "/c1.mp4")], { scene: 1, kind: "clip", state: "made" }),
  ]);
  expect(madeAfter[0].failed).toBeNull();
});

test("a picture and its clip landing together leave the card on the clip, made from that picture", () => {
  const [card] = sceneCards([message([picture(3, "/p3.png")]), message([clip(3, "/c3.mp4")])]);
  expect(card).toMatchObject({
    scene: 3,
    clipOutOfDate: false,
    clips: [{ file: { url: "/c3.mp4" }, picture: { url: "/p3.png" } }],
  });
});

test("a starting picture newer than the scene's clip leaves the clip out of date until the next clip", () => {
  const [stale] = sceneCards([
    message([picture(1, "/p1-a.png")]),
    message([clip(1, "/c1-a.mp4")]),
    message([picture(1, "/p1-b.png")]),
  ]);
  expect(stale.clipOutOfDate).toBe(true);

  const [fresh] = sceneCards([
    message([clip(1, "/c1-a.mp4")]),
    message([picture(1, "/p1-b.png")]),
    message([clip(1, "/c1-b.mp4")]),
  ]);
  expect(fresh.clipOutOfDate).toBe(false);

  const [noClip] = sceneCards([message([picture(1, "/p1-a.png")])]);
  expect(noClip.clipOutOfDate).toBe(false);
});

const note = (id: number, ad: number, scene: number, text: string) => ({ id, ad, scene, text });

test("the notes message in a chat with one ad: a line per note, by scene then when added", () => {
  expect(notesMessage([], "Make it brighter", false)).toBe("Make it brighter");
  expect(
    notesMessage(
      [note(1, 1, 10, "Last"), note(2, 1, 2, " Scrub\nthe tile \n"), note(3, 1, 2, "Then shine")],
      "",
      false,
    ),
  ).toBe("Scene 2: Scrub\nthe tile\nScene 2: Then shine\nScene 10: Last");
});

test("the notes message in a chat with several ads names each note's ad, ads in order", () => {
  expect(
    notesMessage(
      [note(1, 2, 3, "Gift line"), note(2, 1, 4, "Bigger logo"), note(3, 1, 1, "Warmer")],
      "",
      true,
    ),
  ).toBe("Ad 1, scene 1: Warmer\nAd 1, scene 4: Bigger logo\nAd 2, scene 3: Gift line");
});

test("the notes message puts the typed words after a blank line", () => {
  expect(notesMessage([note(1, 1, 2, "Slower")], "  And keep the music.  ", false)).toBe(
    "Scene 2: Slower\n\nAnd keep the music.",
  );
  expect(notesMessage([note(1, 1, 2, "Slower")], "   ", false)).toBe("Scene 2: Slower");
});

test("whole-ad notes come first in their ad, in the order added, and read as whole-ad lines", () => {
  const whole = (id: number, ad: number, text: string) => ({ id, ad, scene: null, text });
  const notes = [
    note(1, 2, 3, "The bracelet looks blurry."),
    whole(2, 2, "The music is too sad.\nMake it feel happier."),
    note(3, 1, 1, "Warmer"),
    whole(4, 2, "Show the price at the end."),
  ];
  expect(notesInOrder(notes).map(({ id }) => id)).toEqual([3, 2, 4, 1]);
  expect(notesMessage(notes, "", true)).toBe(
    "Ad 1, scene 1: Warmer\n" +
      "Ad 2, whole ad: The music is too sad.\nMake it feel happier.\n" +
      "Ad 2, whole ad: Show the price at the end.\n" +
      "Ad 2, scene 3: The bracelet looks blurry.",
  );
  expect(notesMessage([whole(1, 1, " Faster "), note(2, 1, 2, "Slower")], "", false)).toBe(
    "Whole ad: Faster\nScene 2: Slower",
  );
  expect(noteWhere(whole(1, 2, "x"), true)).toBe("Ad 2 · Whole ad");
  expect(noteWhere(whole(1, 1, "x"), false)).toBe("Whole ad");
  expect(noteWhere(note(1, 2, 3, "x"), true)).toBe("Ad 2 · Scene 3");
});

test("a whole-ad note carries no files, and a message whose notes are all on one ad names it", () => {
  const photo = new File(["x"], "mug.png", { type: "image/png" });
  expect(
    noteFiles(
      [
        { id: 1, ad: 2, scene: null, text: "Faster", files: [] },
        { id: 2, ad: 2, scene: 3, text: "Like this", files: [photo] },
      ],
      true,
    ),
  ).toEqual({
    files: [photo],
    ad: 2,
    photoScenes: [3],
    photoAds: [2],
    videoScenes: [],
    videoAds: [],
  });
});

function suggesting(scene: number, text: string): Message {
  return { ...message([]), role: "notice", suggested_note: { scene, text } };
}

function owner(text: string): Message {
  return { ...message([]), role: "user", text };
}

function texts(suggested: ReturnType<typeof suggestedNotes>) {
  return new Map([...suggested].map(([scene, note]) => [scene, note.text]));
}

test("each scene's newest suggested note fills its box until the owner sends anything", () => {
  expect(suggestedNotes([])).toEqual(new Map());
  expect(
    texts(suggestedNotes([suggesting(2, "a"), suggesting(3, "b"), suggesting(2, "c")])),
  ).toEqual(
    new Map([
      [2, "c"],
      [3, "b"],
    ]),
  );
  expect(suggestedNotes([suggesting(2, "a"), owner("go ahead")])).toEqual(new Map());
  expect(
    texts(suggestedNotes([suggesting(2, "a"), owner("go ahead"), suggesting(3, "b")])),
  ).toEqual(new Map([[3, "b"]]));
});

test("what the owner typed wins over the suggestion it was typed over, not a newer one", () => {
  const suggested = new Map([[2, { text: "still hovers", seq: 9 }]]);
  expect(sceneNotes(suggested, new Map())).toEqual(new Map([[2, "still hovers"]]));
  expect(sceneNotes(suggested, new Map([[2, { text: "", over: 9 }]]))).toEqual(new Map([[2, ""]]));
  expect(sceneNotes(suggested, new Map([[2, { text: "", over: 4 }]]))).toEqual(
    new Map([[2, "still hovers"]]),
  );
  expect(sceneNotes(suggested, new Map([[3, { text: "slower", over: null }]]))).toEqual(
    new Map([
      [3, "slower"],
      [2, "still hovers"],
    ]),
  );
});

test("a scene whose new picture failed its fix check waits for the owner, not being remade", () => {
  const before = [
    message([picture(1, "/p1-a.png")]),
    message([clip(1, "/c1-a.mp4")]),
    message([picture(2, "/p2-a.png")]),
    message([clip(2, "/c2-a.mp4")]),
    // Scene 2's new picture lands; scene 1's fix is still being made.
    message([], { scene: 1, kind: "clip", state: "started" }),
    message([picture(2, "/p2-b.png")]),
  ];
  expect(sceneCards(before)[1].beingRemade).toBe(true);

  // Its fix check failed: the owner is asked, so it isn't on its way.
  const [, waiting] = sceneCards([...before, suggesting(2, "The handle still faces away.")]);
  expect(waiting).toMatchObject({ beingRemade: false, busy: false, clipOutOfDate: true });

  const [, answered] = sceneCards([
    ...before,
    suggesting(2, "The handle still faces away."),
    owner("Go ahead"),
  ]);
  expect(answered.beingRemade).toBe(true);
});

function triesNotice(inAd: number | null, onOffer = inAd !== null): Message {
  return {
    ...message([]),
    role: "notice",
    level: "info",
    tries: {
      scene: 2,
      in_ad: inAd,
      on_offer: onOffer,
      picked: 12,
      reason: "Each try spins.",
      clips: [
        { clip: 11, name: "First clip", version: "v1", url: "/t1.mp4", problem: "Floats." },
        { clip: 12, name: "Try 1", version: "v2", url: "/t2.mp4", problem: "Spins." },
        { clip: 13, name: "Try 2", version: "v3", url: "/t3.mp4", problem: "Spins." },
      ],
    },
  };
}

function cardVersion(number: number, more: Partial<CardVersion> = {}): CardVersion {
  return {
    number,
    label: `v${number}`,
    url: `/c${number}.mp4`,
    picture: null,
    verdict: "fail",
    problem: "",
    in_ad: false,
    free: true,
    ...more,
  };
}

test("a card plays the version previewed, else the one in the ad, else none it knows", () => {
  const versions = [cardVersion(1), cardVersion(2, { in_ad: true })];
  expect(versionOnShow(versions, 1)?.number).toBe(1);
  expect(versionOnShow(versions, null)?.number).toBe(2);
  // A preview of a version the scene no longer has falls back to the one in the ad.
  expect(versionOnShow(versions, 7)?.number).toBe(2);
  expect(versionOnShow([cardVersion(1)], null)).toBeNull();
});

test("no version passed when the check passed none of a scene's clips and failed one", () => {
  expect(noVersionPassed([cardVersion(1), cardVersion(2)])).toBe(true);
  expect(noVersionPassed([cardVersion(1), cardVersion(2, { verdict: "unsure" })])).toBe(true);
  expect(noVersionPassed([cardVersion(1), cardVersion(2, { verdict: "not_checked" })])).toBe(true);
  expect(noVersionPassed([cardVersion(1), cardVersion(2, { verdict: "pass" })])).toBe(false);
  // A scene the check never failed, as a talking one, isn't asked.
  expect(noVersionPassed([cardVersion(1, { verdict: "not_checked" })])).toBe(false);
  expect(noVersionPassed([])).toBe(false);
});

test("a clip that carries its sent list keeps the pictures in sent order with their labels", () => {
  const [card] = sceneCards([message([{ ...clip(1, "/c1.mp4"), sent: sentListFixture() }])]);
  const sent = card.clips[0].sent;
  expect(sent?.pictures.map((one) => [one.image, one.url])).toEqual([
    [1, "/media/jobs/fixture/library/14.jpg"],
    [2, "/media/jobs/fixture/library/4.jpg"],
    [3, "/media/jobs/fixture/library/9.jpg"],
    [4, "/media/jobs/fixture/library/11.jpg"],
    [5, "/media/jobs/fixture/library/12.jpg"],
    [6, "/media/jobs/fixture/library/13.jpg"],
    [7, "/media/jobs/fixture/person-in-room.jpg"],
    [8, "/media/jobs/fixture/library/2.jpg"],
    [9, "/media/jobs/fixture/library/3.jpg"],
  ]);
  expect(sent?.pictures[1].label).toBe("A hand squeezing the press over a bowl.");
});

test("a clip made before anything was recorded carries the empty list and shows nothing sent", () => {
  const [card] = sceneCards([message([{ ...clip(1, "/c1.mp4"), sent: EMPTY_SENT_LIST }])]);
  expect(card.clips[0].sent).toBeNull();
});

test("after a give-up the scene's card shows the try kept in the ad and what it was sent", () => {
  // The kept try is never posted as a file of its own: the notice of every try carries it.
  const notice = triesNotice(13);
  notice.tries!.clips[2].sent = sentListFixture();
  const [card] = sceneCards([message([clip(2, "/t1.mp4")]), notice]);
  expect(card.clips.map((one) => one.file.url)).toEqual(["/t1.mp4", "/t3.mp4"]);
  expect(card.clips[1].sent?.pictures.map((one) => one.image)).toEqual(
    sentListFixture().pictures.map((one) => one.image),
  );
});

test("a tries notice whose try in the ad is already the scene's clip adds no clip", () => {
  const notice = triesNotice(11);
  const [card] = sceneCards([message([clip(2, "/t1.mp4")]), notice]);
  expect(card.clips.map((one) => one.file.url)).toEqual(["/t1.mp4"]);
});

test("a scene-agent clip shows the starting picture sent to the video model", () => {
  const [card] = sceneCards([
    message([
      {
        ...clip(1, "/c1.mp4"),
        sent: {
          ...EMPTY_SENT_LIST,
          starting_picture: { file: "start.png", url: "/media/start.png" },
        },
      },
    ]),
  ]);
  expect(card.clips[0].sent?.pictures).toEqual([
    { image: 1, label: "Starting picture", url: "/media/start.png" },
  ]);
});
