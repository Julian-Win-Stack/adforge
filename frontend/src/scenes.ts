import type { Attachment, CardVersion, Message, SceneGiveUp, SceneStep } from "./api";

/** One version of a scene's clip, with the starting picture it was made from (the scene's
 * latest picture when the clip landed), which is its first frame, and what was sent to
 * make it, when anything is known. */
export type SceneClip = { file: Attachment; picture: Attachment | null; sent: ClipSent | null };

/** The pictures one clip was sent, in the order they went (Image 1 first): the first is
 * the clip's poster when it was made from no starting picture of the scene's. */
export type ClipSent = { pictures: { image: number; label: string; url: string }[] };

/** What a clip's attachment says it was sent, or null when it says no picture: a clip made
 * before anything was recorded carries the empty list. The one place the chat's sent list
 * is read. */
export function clipSent(clip: Attachment): ClipSent | null {
  const sent = clip.sent;
  if (!sent || "owner_footage" in sent) return null;
  const pictures = sent.starting_picture
    ? [{ image: 1, label: "Starting picture", url: sent.starting_picture.url }]
    : sent.pictures.map(({ image, label, url }) => ({ image, label, url }));
  return pictures.length > 0 ? { pictures } : null;
}

/** What the chat shows of one scene: every clip made for it, oldest first, its latest
 * starting picture, what is being made for it now, and what its last try failed to make. */
export type SceneCard = {
  scene: number;
  clips: SceneClip[];
  picture: Attachment | null;
  /** A starting picture landed after the latest clip, so that clip will be made again from
   * it (a new picture always means a new clip). Until it is, the card keeps the old clip. */
  clipOutOfDate: boolean;
  /** What is being made for the scene now, and whether it replaces one already made. */
  making: { kind: SceneStep["kind"]; remaking: boolean } | null;
  /** What the scene's last try ended with nothing made for, until something starts again. */
  failed: SceneStep["kind"] | null;
  gaveUp?: SceneGiveUp;
  /** The scene has a clip and a new one is on its way: its picture or clip is being made
   * again, or a new picture means a new clip while the ad is still being worked on, and
   * nothing has failed. Until the new clip lands, the card keeps the old one. Which step is
   * redone isn't the owner's concern. */
  beingRemade: boolean;
  /** Something is being made for the scene now: first time or again. */
  busy: boolean;
};

export function messageAd(message: Message): number {
  return message.step?.ad ?? message.ad ?? 1;
}

export function attachmentAd(message: Message, attachment: Attachment): number {
  return attachment.ad ?? messageAd(message);
}

export function isFinishedAd(message: Message, attachment: Attachment): boolean {
  if (attachment.finished_ad !== undefined)
    return attachment.finished_ad && message.role === "agent";
  return (
    message.role === "agent" &&
    message.step === null &&
    attachment.kind === "video" &&
    attachment.scene === null &&
    attachment.sent == null
  );
}

/** Ad numbers with work in the conversation, including old work whose number was implicit. */
export function adsInHistory(messages: Message[]): number[] {
  const ads = new Set<number>();
  for (const message of messages) {
    if (message.ad || message.step || message.watch || message.tries || message.suggested_note) {
      ads.add(messageAd(message));
    }
    for (const attachment of message.attachments) {
      if (attachment.ad || attachment.scene !== null || isFinishedAd(message, attachment)) {
        ads.add(attachmentAd(message, attachment));
      }
    }
  }
  return [...ads];
}

/** Keep the scene events for one ad. An unscoped owner message can answer any ad's note. */
export function messagesForAd(messages: Message[], ad: number): Message[] {
  return messages
    .filter((message) => message.role !== "user" || message.ad === undefined || message.ad === ad)
    .map((message) => {
      const here = messageAd(message) === ad;
      return {
        ...message,
        attachments: message.attachments.filter(
          (attachment) => attachmentAd(message, attachment) === ad,
        ),
        step: here ? message.step : null,
        watch: here ? message.watch : null,
        tries: here ? message.tries : null,
        suggested_note: here ? message.suggested_note : null,
      };
    });
}

export function emptySceneCard(scene: number): SceneCard {
  return {
    scene,
    clips: [],
    picture: null,
    clipOutOfDate: false,
    making: null,
    failed: null,
    beingRemade: false,
    busy: false,
  };
}

/** One card per scene that has a starting picture or a clip, or one being made, in scene
 * order. Built from the whole conversation in order, so the newest message about a scene
 * wins, and reopening a session gives the same cards as having watched it. Files without a
 * scene number (the finished ad, the portrait, the voice, the owner's photos) make no card. */
export function sceneCards(messages: Message[]): SceneCard[] {
  const cards = new Map<number, SceneCard>();
  const card = (scene: number) => {
    let found = cards.get(scene);
    if (found === undefined) {
      found = emptySceneCard(scene);
      cards.set(scene, found);
    }
    return found;
  };

  for (const message of messages) {
    if (message.watch) card(message.watch.scene);
    for (const attachment of message.attachments) {
      if (attachment.scene === null) continue;
      const scene = card(attachment.scene);
      if (attachment.kind === "picture") {
        scene.picture = attachment;
        scene.clipOutOfDate = scene.clips.length > 0;
      } else {
        scene.clips.push({ file: attachment, picture: scene.picture, sent: clipSent(attachment) });
        scene.clipOutOfDate = false;
      }
    }

    // A give-up's try kept in the ad is never posted as a file of its own: the notice of
    // every try carries it, and what it was sent.
    const kept = message.tries?.clips.find((one) => one.clip === message.tries?.in_ad);
    if (message.tries && kept) {
      const scene = card(message.tries.scene);
      if (scene.clips.at(-1)?.file.url !== kept.url) {
        const file: Attachment = {
          position: 0,
          kind: "video",
          url: kept.url,
          scene: message.tries.scene,
          version: kept.version,
          sent: kept.sent ?? null,
        };
        scene.clips.push({ file, picture: scene.picture, sent: clipSent(file) });
        scene.clipOutOfDate = false;
      }
    }

    const step = message.step;
    if (step === null) continue;
    const scene = card(step.scene);
    if (step.state === "started") {
      const made = step.kind === "clip" ? scene.clips.length > 0 : scene.picture !== null;
      scene.making = { kind: step.kind, remaking: made };
      scene.failed = null;
      continue;
    }
    if (scene.making?.kind === step.kind) scene.making = null;
    scene.failed = step.state === "not_made" ? step.kind : null;
  }

  // A new picture only promises a new clip while something is still being made: a run that
  // stopped in between leaves the scene waiting, not busy.
  // A scene whose new picture failed its fix check waits for the owner's answer, not the run.
  const working = [...cards.values()].some((scene) => scene.making !== null);
  const waiting = suggestedNotes(messages);
  for (const scene of cards.values()) {
    scene.beingRemade =
      scene.clips.length > 0 &&
      scene.failed === null &&
      (scene.making !== null || (scene.clipOutOfDate && working && !waiting.has(scene.scene)));
    scene.busy = scene.making !== null || scene.beingRemade;
  }
  return [...cards.values()].sort((a, b) => a.scene - b.scene);
}

/** A note the owner added on one scene of one ad, or on the whole ad (`scene` null), waiting
 * in the message box to be sent. `id` says when it was added: a later note has a larger one. */
export type ListedNote = { id: number; ad: number; scene: number | null; text: string };

/** The notes in the order the message box lists and sends them: by ad; within an ad, its
 * whole-ad notes first, then its scenes in order; then when they were added. */
export function notesInOrder<Note extends ListedNote>(notes: readonly Note[]): Note[] {
  // Scenes are numbered from 1, so a whole-ad note sorts before every scene.
  return [...notes].sort((x, y) => x.ad - y.ad || (x.scene ?? 0) - (y.scene ?? 0) || x.id - y.id);
}

/** Where a note is, as its row in the message box names it: "Ad 1 · Scene 2" or
 * "Ad 1 · Whole ad", or "Scene 2" or "Whole ad" in a chat with one ad. */
export function noteWhere({ ad, scene }: ListedNote, multiAd: boolean): string {
  const on = scene === null ? "Whole ad" : `Scene ${scene}`;
  return multiAd ? `Ad ${ad} · ${on}` : on;
}

/** The words of a message that carries notes: one line per note, in the list's order, each
 * kept whole (its line breaks too) and written "Ad 2, scene 3: ..." or "Ad 2, whole ad: ...",
 * or, in a chat with one ad, "Scene 3: ..." or "Whole ad: ..."; then a blank line and the
 * typed words when there are any. */
export function notesMessage(
  notes: readonly ListedNote[],
  typed: string,
  multiAd: boolean,
): string {
  const lines = notesInOrder(notes).map(({ ad, scene, text }) => {
    const on = scene === null ? "whole ad" : `scene ${scene}`;
    const where = multiAd ? `Ad ${ad}, ${on}` : on[0].toUpperCase() + on.slice(1);
    return `${where}: ${text.trim()}`;
  });
  const words = typed.trim();
  if (lines.length === 0) return typed;
  return words ? `${lines.join("\n")}\n\n${words}` : lines.join("\n");
}

/** A note suggested for a scene's card, and the message that suggested it. */
export type SuggestedNote = { text: string; seq: number };

/** The note each scene's card is filled with until the owner writes their own: the newest
 * one a message suggests for it, as when the check of a fix found the change missing. Once
 * the owner has sent anything since, it was answered and fills nothing. */
export function suggestedNotes(messages: Message[]): Map<number, SuggestedNote> {
  const suggested = new Map<number, SuggestedNote>();
  for (const message of messages) {
    if (message.role === "user") suggested.clear();
    if (message.suggested_note)
      suggested.set(message.suggested_note.scene, {
        text: message.suggested_note.text,
        seq: message.seq,
      });
  }
  return suggested;
}

/** What the owner typed in a scene's box, and the suggestion it was there when they did, if
 * any: a newer suggestion replaces it. */
export type TypedNote = { text: string; over: number | null };

/** Each scene's note: what the owner typed, unless a suggestion came after it, then the
 * suggestion. */
export function sceneNotes(
  suggested: ReadonlyMap<number, SuggestedNote>,
  typed: ReadonlyMap<number, TypedNote>,
): Map<number, string> {
  const notes = new Map<number, string>();
  for (const [scene, note] of typed) notes.set(scene, note.text);
  for (const scene of suggestionShown(suggested, typed)) {
    notes.set(scene, suggested.get(scene)!.text);
  }
  return notes;
}

/** The scenes whose box still holds the suggestion as it came: the owner hasn't typed in it
 * since. */
export function suggestionShown(
  suggested: ReadonlyMap<number, SuggestedNote>,
  typed: ReadonlyMap<number, TypedNote>,
): Set<number> {
  return new Set(
    [...suggested]
      .filter(([scene, suggestion]) => typed.get(scene)?.over !== suggestion.seq)
      .map(([scene]) => scene),
  );
}

/** Whether the finished ad has been made: the producer's message showing it carries that one
 * video and no scene's. The fix check's notice shows a scene's old and new clips without
 * their scene, so it is no finished ad. */
export function adFinished(messages: Message[]): boolean {
  return messages.some((message) =>
    message.attachments.some((file) => isFinishedAd(message, file)),
  );
}

/** What a scene's card plays and names: the version being previewed when there is one, else
 * the one in the ad. Null when neither is known, as when no clip says the scene's line as it
 * stands: the card then shows its newest clip from the chat. */
export function versionOnShow(
  versions: CardVersion[],
  previewing: number | null,
): CardVersion | null {
  return (
    versions.find((one) => one.number === previewing) ?? versions.find((one) => one.in_ad) ?? null
  );
}

/** Whether the clip judge passed none of a scene's clips and failed one: the card asks the
 * owner to pick the best one. A scene it never failed, as a talking one it never looks at,
 * isn't asked. */
export function noVersionPassed(versions: CardVersion[]): boolean {
  return (
    !versions.some((one) => one.verdict === "pass") &&
    versions.some((one) => one.verdict === "fail")
  );
}
