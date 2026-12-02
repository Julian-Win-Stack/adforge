import { useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import {
  ApiError,
  INITIAL_SCENE_PLAN,
  getSceneVersions,
  putVersionInAd,
  revisionOf,
  sameScenePlan,
} from "./api";
import type {
  CardStartingPicture,
  CardVersion,
  Message,
  ScenePlanRevision,
  SceneVersions,
} from "./api";
import {
  adsInHistory,
  emptySceneCard,
  messagesForAd,
  nonBlankNotes,
  notesMessage,
  sceneCards,
  sceneNotes,
  suggestedNotes,
  suggestionShown,
  type SceneCard,
  type TypedNote,
} from "./scenes";

/** The photos the owner may send with one scene's note (Julian, Oct 15). */
export const MOST_NOTE_PHOTOS = 3;

const SCENE_POLL_MS = 2000;

/** A photo or video sent with a scene's note, and that scene. */
export type NoteAttachment = { file: File; scene: number };

/** A chat notice asks for this exact clip to be opened; each tap is a new request. */
export type WatchClip = { ad: number; scene: number; clip: number; request: number };

/** The app asks the owner to look at a scene: a notice's link to one of its clips (`clip`),
 * or a note it suggests or tries it shows for the owner to pick from (no clip). Each is a
 * new request, so the ads panel opens on it even after the owner opened another scene. */
export type SceneAsk = { ad: number; scene: number; clip: number | null; request: number };

/** Everything the owner can do to one ad's scenes in the ads panel. Kept by the chat, not the
 * panel, so a note survives the panel closing, another ad's tab, or the ad made again. */
export type SceneWork = {
  ad: number;
  revision: number;
  cards: SceneCard[];
  /** Each scene's saved clips, including the ones whose checks are still running. */
  versions: ReadonlyMap<number, CardVersion[]>;
  /** Each scene's saved starting pictures and their end pictures, newest first. */
  pictures: ReadonlyMap<number, CardStartingPicture[]>;
  /** Put a scene's version in the ad; rejects with the server's reason when it can't. */
  putInAd: (scene: number, version: number) => Promise<void>;
  /** What each scene's note box holds: what the owner typed, else the suggestion. */
  notes: ReadonlyMap<number, string>;
  /** The scenes whose note is still the agent's suggestion, untouched by the owner. */
  suggested: ReadonlySet<number>;
  setNote: (scene: number, note: string) => void;
  attachments: ReadonlyMap<number, File[]>;
  addAttachments: (scene: number, files: Iterable<File>) => void;
  removeAttachment: (scene: number, index: number) => void;
  /** The scenes with words in their note, in scene order. */
  noted: number[];
  /** Scenes with a file but no words saying what to take from it, in scene order. */
  wordless: [number, File[]][];
  sendable: boolean;
  sending: boolean;
  error: string | null;
  /** The scene opened in the ads panel (null once the owner closed it again), and the app's
   * ask it answers, so a later ask opens its own scene. Kept here, not in the panel, so a
   * rebuilt ad landing as the newest one keeps the scene open. */
  opened: { scene: number | null; request?: number } | null;
  open: (scene: number | null, request?: number) => void;
  /** A scene's last swap until the owner does anything else, so it can be undone: `from` is
   * null when no clip was in the ad before it. Kept here for the same reason. */
  swap: { scene: number; to: number; from: number | null } | null;
  setSwap: (swap: { scene: number; to: number; from: number | null } | null) => void;
  /** Sends every note as one message, one "Scene N: ..." line each, every file with its
   * scene; the notes clear once it is taken. */
  send: () => Promise<void>;
};

type AdEdits = {
  typed: ReadonlyMap<number, TypedNote>;
  attachments: ReadonlyMap<number, File[]>;
  opened: SceneWork["opened"];
  swap: SceneWork["swap"];
  sending: boolean;
  error: string | null;
};

const NO_EDITS: AdEdits = {
  typed: new Map(),
  attachments: new Map(),
  opened: null,
  swap: null,
  sending: false,
  error: null,
};

function sceneKey({ ad = 1, scene }: Pick<SceneVersions, "ad" | "scene">) {
  return `${ad}:${scene}`;
}

export function useSceneWork({
  sessionId,
  messages,
  watch,
  scenePlan = INITIAL_SCENE_PLAN,
  onSend,
}: {
  sessionId: string | null;
  messages: Message[];
  watch: WatchClip | null;
  scenePlan?: ScenePlanRevision;
  onSend: (text: string, attachments: NoteAttachment[], ad?: number) => Promise<void>;
}): {
  byAd: ReadonlyMap<number, SceneWork>;
  cards: SceneCard[];
  multiAd: boolean;
  waitingOnNotes: boolean;
} {
  const history = useMemo(() => {
    return new Map(
      adsInHistory(messages).map((ad) => {
        const scoped = messagesForAd(messages, ad);
        return [ad, { cards: sceneCards(scoped), suggestions: suggestedNotes(scoped) }];
      }),
    );
  }, [messages]);
  const [saved, setSaved] = useState<SceneVersions[]>([]);
  const [edits, setEdits] = useState<ReadonlyMap<number, AdEdits>>(new Map());
  const [knownPlan, setKnownPlan] = useState(scenePlan);
  if (!sameScenePlan(knownPlan, scenePlan)) {
    // Only the changed ad's scene numbers may now point to different rows.
    const unchanged = (ad: number) => revisionOf(knownPlan, ad) === revisionOf(scenePlan, ad);
    setKnownPlan(scenePlan);
    setSaved(saved.filter(({ ad = 1 }) => unchanged(ad)));
    setEdits(new Map([...edits].filter(([ad]) => unchanged(ad))));
  }
  const currentPlan = useRef(scenePlan);
  useLayoutEffect(() => {
    currentPlan.current = scenePlan;
  }, [scenePlan]);
  const lastSeq = messages.at(-1)?.seq ?? 0;
  const anyAd = history.size > 0;
  const working = [...history.values()].some(({ cards }) => cards.some((card) => card.busy));
  // A poll may include older versions of a just-swapped scene and new work for other scenes.
  const swapRevision = useRef(0);
  const lastSwap = useRef(new Map<string, number>());
  useEffect(() => {
    if (sessionId === null || !anyAd) return;
    let current = true;
    let next: ReturnType<typeof setTimeout>;
    async function load(id: string) {
      const atStart = swapRevision.current;
      let looking = watch !== null;
      try {
        const { scenes: found, scenePlan: foundPlan, stale } = await getSceneVersions(id);
        if (
          current &&
          sameScenePlan(currentPlan.current, scenePlan) &&
          !stale &&
          sameScenePlan(foundPlan, scenePlan)
        ) {
          const swapped = new Set(
            [...lastSwap.current].filter(([, revision]) => revision > atStart).map(([key]) => key),
          );
          setSaved((before) => [
            ...found.filter((one) => one.scene > 0 && !swapped.has(sceneKey(one))),
            ...before.filter((one) => swapped.has(sceneKey(one))),
          ]);
          looking =
            watch !== null &&
            !found
              .find((one) => (one.ad ?? 1) === watch.ad && one.scene === watch.scene)
              ?.versions.some((one) => one.clip === watch.clip);
        } else if (current) {
          // An empty fenced read is a retry, even if there is no active work.
          looking = true;
        }
      } catch {
        // The chat's poll reports a lost connection. Active scenes and requests retry.
      }
      // Pictures, clips and check results can land between chat messages.
      if (current && (working || looking)) next = setTimeout(() => load(id), SCENE_POLL_MS);
    }
    load(sessionId);
    return () => {
      current = false;
      clearTimeout(next);
    };
  }, [sessionId, lastSeq, anyAd, watch, working, scenePlan]);

  function currentFor(ad: number): boolean {
    return revisionOf(currentPlan.current, ad) === revisionOf(scenePlan, ad);
  }

  function updateAd(ad: number, change: (old: AdEdits) => Partial<AdEdits>) {
    if (!currentFor(ad)) return;
    setEdits((all) => {
      const had = all.get(ad) ?? NO_EDITS;
      return new Map(all).set(ad, { ...had, ...change(had) });
    });
  }

  const ads = [...new Set([...history.keys(), ...saved.map((one) => one.ad ?? 1)])].sort(
    (a, b) => a - b,
  );
  const multiAd = ads.length > 1 || ads.some((ad) => ad !== 1);
  const byAd = new Map<number, SceneWork>();
  for (const ad of ads) {
    const group = history.get(ad);
    const { typed, attachments, opened, swap, sending, error } = edits.get(ad) ?? NO_EDITS;
    const suggestions = group?.suggestions ?? new Map();
    const notes = sceneNotes(suggestions, typed);
    const noted = nonBlankNotes(notes)
      .map(([scene]) => scene)
      .sort((a, b) => a - b);
    // A file goes only with words saying what to take from it.
    const wordless = [...attachments]
      .filter(([scene, added]) => added.length > 0 && !notes.get(scene)?.trim())
      .sort(([a], [b]) => a - b);
    const sendable = noted.length > 0 && wordless.length === 0;

    const current = saved.filter((one) => (one.ad ?? 1) === ad);
    const cards = new Map(group?.cards.map((card) => [card.scene, card]));
    for (const { scene, picture } of current) {
      if (!cards.has(scene)) {
        const card = emptySceneCard(scene);
        if (picture) card.picture = { position: 1, scene, kind: "picture", url: picture };
        cards.set(scene, card);
      }
    }
    byAd.set(ad, {
      ad,
      revision: revisionOf(scenePlan, ad),
      cards: [...cards.values()].sort((a, b) => a.scene - b.scene),
      versions: new Map(current.map(({ scene, versions }) => [scene, versions])),
      pictures: new Map(current.map(({ scene, pictures }) => [scene, pictures ?? []])),
      async putInAd(scene, version) {
        if (!currentFor(ad)) return;
        const after = await putVersionInAd(
          sessionId as string,
          scene,
          version,
          multiAd ? ad : undefined,
        );
        if (!currentFor(ad)) return;
        const key = sceneKey({ ad, scene });
        lastSwap.current.set(key, ++swapRevision.current);
        setSaved((before) => [
          ...before.filter((one) => sceneKey(one) !== key),
          { ...before.find((one) => sceneKey(one) === key), ...after, ad },
        ]);
      },
      notes,
      suggested: suggestionShown(suggestions, typed),
      setNote(scene, note) {
        updateAd(ad, (had) => ({
          typed: new Map(had.typed).set(scene, {
            text: note,
            over: suggestions.get(scene)?.seq ?? null,
          }),
        }));
      },
      attachments,
      addAttachments(scene, files) {
        updateAd(ad, (had) => {
          const have = had.attachments.get(scene) ?? [];
          // Every pasted screenshot is named alike, so only the very same file is one already in.
          const fresh = [...new Set(files)].filter((file) => !have.includes(file));
          let photoCount = have.filter((file) => !file.type.startsWith("video/")).length;
          const accepted = fresh.filter(
            (file) => file.type.startsWith("video/") || ++photoCount <= MOST_NOTE_PHOTOS,
          );
          return { attachments: new Map(had.attachments).set(scene, [...have, ...accepted]) };
        });
      },
      removeAttachment(scene, index) {
        updateAd(ad, (had) => ({
          attachments: new Map(had.attachments).set(
            scene,
            (had.attachments.get(scene) ?? []).filter((_, i) => i !== index),
          ),
        }));
      },
      opened,
      open: (scene, request) => updateAd(ad, () => ({ opened: { scene, request } })),
      swap,
      setSwap: (swap) => updateAd(ad, () => ({ swap })),
      noted,
      wordless,
      sendable,
      sending,
      error,
      async send() {
        if (sending || !sendable || !currentFor(ad)) return;
        updateAd(ad, () => ({ sending: true, error: null }));
        try {
          await onSend(
            notesMessage(notes),
            [...attachments]
              .sort(([a], [b]) => a - b)
              .flatMap(([scene, added]) => added.map((file) => ({ file, scene }))),
            multiAd ? ad : undefined,
          );
          updateAd(ad, () => ({ typed: new Map(), attachments: new Map() }));
        } catch (e) {
          updateAd(ad, () => ({
            error: e instanceof ApiError ? e.message : "Couldn't reach the server. Try again.",
          }));
        } finally {
          updateAd(ad, () => ({ sending: false }));
        }
      },
    });
  }
  return {
    byAd,
    cards: [...byAd.values()].flatMap((work) => work.cards),
    multiAd,
    waitingOnNotes: [...history.values()].some(({ suggestions }) => suggestions.size > 0),
  };
}

/** The send button's words: "Fix scenes" with no note, else how many scenes it fixes. */
export function fixLabel(noted: number): string {
  return noted === 0 ? "Fix scenes" : `Fix ${noted} scene${noted === 1 ? "" : "s"}`;
}

/** What the owner must still write before notes can go: the first scene with a file and no
 * words, or null. */
export function wordlessHint(wordless: [number, File[]][]): string | null {
  if (wordless.length === 0) return null;
  const [scene, files] = wordless[0];
  const kind = files.some((file) => file.type.startsWith("video/")) ? "attachment" : "photo";
  return `Say in scene ${scene}'s note what to take from its ${kind}${files.length === 1 ? "" : "s"}.`;
}
