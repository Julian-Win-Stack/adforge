import { useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { useUnsentWork } from "./newVersion";
import {
  INITIAL_SCENE_PLAN,
  getSceneVersions,
  isVideoFile,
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
  notesInOrder,
  sceneCards,
  sceneNotes,
  suggestedNotes,
  suggestionShown,
  type ListedNote,
  type SceneCard,
  type TypedNote,
} from "./scenes";

/** The photos the owner may send with one scene's note (Julian, Oct 15). */
export const MOST_NOTE_PHOTOS = 3;

const SCENE_POLL_MS = 2000;

/** A note the owner added on a scene, with the photos and videos that go with it, or on the
 * whole ad (`scene` null), which carries words only. */
export type SceneNote = ListedNote & { files: File[] };

/** The chat's one list of notes, on scenes and on whole ads, shown and sent by the message
 * box. */
export type NoteList = {
  /** In the order the list shows and sends them. */
  notes: SceneNote[];
  /** The chat has several ads: each note names its ad. */
  multiAd: boolean;
  /** Whether the message box shows the list: it opens whenever a note is added. */
  open: boolean;
  setOpen: (open: boolean) => void;
  /** Changes a note's words; empty words remove it. */
  change: (id: number, text: string) => void;
  remove: (id: number) => void;
  /** After a send: the notes that went (by id) leave the list, and every note box is empty.
   * A note added while the message was on its way stays for the next one. */
  clear: (sent: readonly number[]) => void;
};

/** What a message carrying `notes` sends besides its words: every scene note's files in the
 * list's order, each with its scene and, in a chat with several ads, its ad; and the message's
 * own ad when every note is on one ad of such a chat. A whole-ad note has no files. */
export function noteFiles(
  notes: readonly SceneNote[],
  multiAd: boolean,
): {
  files: File[];
  ad?: number;
  photoScenes: number[];
  photoAds?: number[];
  videoScenes: number[];
  videoAds?: number[];
} {
  const sent = notesInOrder(notes).flatMap(({ ad, scene, files }) =>
    scene === null ? [] : files.map((file) => ({ file, ad, scene, video: isVideoFile(file) })),
  );
  const ads = new Set(notes.map(({ ad }) => ad));
  const photos = sent.filter(({ video }) => !video);
  const videos = sent.filter(({ video }) => video);
  return {
    files: sent.map(({ file }) => file),
    ad: multiAd && ads.size === 1 ? [...ads][0] : undefined,
    photoScenes: photos.map(({ scene }) => scene),
    videoScenes: videos.map(({ scene }) => scene),
    ...(multiAd && {
      photoAds: photos.map(({ ad }) => ad),
      videoAds: videos.map(({ ad }) => ad),
    }),
  };
}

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
  drafts: ReadonlyMap<number, string>;
  /** The scenes whose note box still holds the agent's suggestion, untouched by the owner. */
  suggested: ReadonlySet<number>;
  setDraft: (scene: number, note: string) => void;
  /** The files in each scene's note box. */
  attachments: ReadonlyMap<number, File[]>;
  addAttachments: (scene: number, files: Iterable<File>) => void;
  removeAttachment: (scene: number, index: number) => void;
  /** Moves a scene's note box, words and files, into the chat's list of notes, and empties
   * it. Nothing moves without words. */
  add: (scene: number) => void;
  /** Puts a note of the app's own words straight into the list, as "Ask to refilm" does. */
  addNote: (scene: number, text: string) => void;
  /** The photos a scene's notes hold, in the list and in its note box. */
  photosOn: (scene: number) => number;
  /** The scenes with a note in the list, in scene order. */
  noted: number[];
  /** The ad's Whole ad box: what is typed in it, and its notes waiting in the list. */
  wholeAd: {
    draft: string;
    setDraft: (note: string) => void;
    /** Moves the box's words into the chat's list of notes and empties it. Nothing moves
     * without words. */
    add: () => void;
    /** How many of this ad's whole-ad notes the list holds. */
    added: number;
  };
  /** The scene opened in the ads panel (null once the owner closed it again), and the app's
   * ask it answers, so a later ask opens its own scene. Kept here, not in the panel, so a
   * rebuilt ad landing as the newest one keeps the scene open. */
  opened: { scene: number | null; request?: number } | null;
  open: (scene: number | null, request?: number) => void;
  /** A scene's last swap until the owner does anything else, so it can be undone: `from` is
   * null when no clip was in the ad before it. Kept here for the same reason. */
  swap: { scene: number; to: number; from: number | null } | null;
  setSwap: (swap: { scene: number; to: number; from: number | null } | null) => void;
};

type AdEdits = {
  typed: ReadonlyMap<number, TypedNote>;
  /** What is typed in the ad's Whole ad box. */
  wholeAd: string;
  attachments: ReadonlyMap<number, File[]>;
  opened: SceneWork["opened"];
  swap: SceneWork["swap"];
};

const NO_EDITS: AdEdits = {
  typed: new Map(),
  wholeAd: "",
  attachments: new Map(),
  opened: null,
  swap: null,
};

const isPhoto = (file: File) => !isVideoFile(file);

function sceneKey({ ad = 1, scene }: Pick<SceneVersions, "ad" | "scene">) {
  return `${ad}:${scene}`;
}

const NONE_DROPPED: readonly number[] = [];

export function useSceneWork({
  sessionId,
  messages,
  watch,
  scenePlan = INITIAL_SCENE_PLAN,
  sceneCardVersion = 0,
  dropped = NONE_DROPPED,
}: {
  sessionId: string | null;
  messages: Message[];
  watch: WatchClip | null;
  scenePlan?: ScenePlanRevision;
  sceneCardVersion?: number;
  /** The ads the owner said not to make: their listed notes leave the list. */
  dropped?: readonly number[];
}): {
  byAd: ReadonlyMap<number, SceneWork>;
  noteList: NoteList;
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
  // The chat's notes, in the order they were added.
  const [listed, setListed] = useState<SceneNote[]>([]);
  // The list as last shown, for a send that finishes after notes were added behind it.
  const listedNow = useRef(listed);
  useLayoutEffect(() => {
    listedNow.current = listed;
  }, [listed]);
  const [listOpen, setListOpen] = useState(false);
  const [knownPlan, setKnownPlan] = useState(scenePlan);
  if (!sameScenePlan(knownPlan, scenePlan)) {
    // Only the changed ad's scene numbers may now point to different rows.
    const unchanged = (ad: number) => revisionOf(knownPlan, ad) === revisionOf(scenePlan, ad);
    setKnownPlan(scenePlan);
    setSaved(saved.filter(({ ad = 1 }) => unchanged(ad)));
    // A replanned ad keeps only its Whole ad box's words, which name no scene.
    setEdits(
      new Map(
        [...edits].map(([ad, had]) => [
          ad,
          unchanged(ad) ? had : { ...NO_EDITS, wholeAd: had.wholeAd },
        ]),
      ),
    );
    // A replanned ad's scene numbers may name other scenes now: its scene notes go, and its
    // whole-ad notes stay.
    setListed(listed.filter(({ ad, scene }) => scene === null || unchanged(ad)));
  }
  if (listed.some(({ ad }) => dropped.includes(ad))) {
    // A dropped ad is made no more: notes for its scenes have nothing to go to.
    setListed(listed.filter(({ ad }) => !dropped.includes(ad)));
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
  }, [sessionId, lastSeq, anyAd, watch, working, scenePlan, sceneCardVersion]);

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

  function listNote(ad: number, scene: number | null, text: string, files: File[]) {
    if (!text.trim() || !currentFor(ad)) return;
    // Later than every note in the list, so the list's order says when each was added.
    const id = (all: SceneNote[]) => Math.max(0, ...all.map((note) => note.id)) + 1;
    setListed((all) => [...all, { id: id(all), ad, scene, text: text.trim(), files }]);
    setListOpen(true);
  }

  // Words typed in a scene's box or the Whole ad box, or files picked before Add, hold off
  // the reload after a deploy (newVersion.ts): they live only in this tab.
  useUnsentWork(
    [...edits.values()].some(
      ({ typed, wholeAd, attachments }) =>
        wholeAd.trim() !== "" ||
        [...typed.values()].some(({ text }) => text.trim() !== "") ||
        [...attachments.values()].some((files) => files.length > 0),
    ),
  );

  const byAd = new Map<number, SceneWork>();
  for (const ad of ads) {
    const group = history.get(ad);
    const { typed, wholeAd, attachments, opened, swap } = edits.get(ad) ?? NO_EDITS;
    const suggestions = group?.suggestions ?? new Map();
    const drafts = sceneNotes(suggestions, typed);
    const onAd = listed.filter((note) => note.ad === ad);
    const noted = [...new Set(onAd.flatMap(({ scene }) => (scene === null ? [] : [scene])))].sort(
      (a, b) => a - b,
    );
    const listedPhotos = (scene: number) =>
      onAd.filter((note) => note.scene === scene).flatMap(({ files }) => files.filter(isPhoto))
        .length;
    // What the owner typed in a scene's box, over the suggestion it holds.
    const typedOver = (had: AdEdits, scene: number, text: string) =>
      new Map(had.typed).set(scene, { text, over: suggestions.get(scene)?.seq ?? null });

    const current = saved.filter((one) => (one.ad ?? 1) === ad);
    const cards = new Map(group?.cards.map((card) => [card.scene, card]));
    for (const { scene, picture, gave_up } of current) {
      const existing = cards.get(scene);
      if (!existing) {
        const card = emptySceneCard(scene);
        if (picture) card.picture = { position: 1, scene, kind: "picture", url: picture };
        cards.set(scene, { ...card, gaveUp: gave_up });
      } else if (gave_up) {
        cards.set(scene, { ...existing, gaveUp: gave_up });
      }
    }
    // The handlers below read the current plan's ref only when called, after render. (The
    // check couldn't see this while the hook held a try/finally, which it skips.)
    // eslint-disable-next-line react-hooks/refs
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
      drafts,
      suggested: suggestionShown(suggestions, typed),
      setDraft(scene, note) {
        updateAd(ad, (had) => ({ typed: typedOver(had, scene, note) }));
      },
      attachments,
      addAttachments(scene, files) {
        updateAd(ad, (had) => {
          const have = had.attachments.get(scene) ?? [];
          // Every pasted screenshot is named alike, so only the very same file is one already in.
          const fresh = [...new Set(files)].filter((file) => !have.includes(file));
          let photoCount = have.filter(isPhoto).length + listedPhotos(scene);
          const accepted = fresh.filter(
            (file) => isVideoFile(file) || ++photoCount <= MOST_NOTE_PHOTOS,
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
      add(scene) {
        const text = drafts.get(scene) ?? "";
        if (!text.trim()) return;
        listNote(ad, scene, text, attachments.get(scene) ?? []);
        updateAd(ad, (had) => ({
          typed: typedOver(had, scene, ""),
          attachments: new Map(had.attachments).set(scene, []),
        }));
      },
      addNote(scene, text) {
        listNote(ad, scene, text, []);
      },
      photosOn: (scene) =>
        listedPhotos(scene) + (attachments.get(scene) ?? []).filter(isPhoto).length,
      noted,
      wholeAd: {
        draft: wholeAd,
        setDraft: (note) => updateAd(ad, () => ({ wholeAd: note })),
        add() {
          if (!wholeAd.trim()) return;
          listNote(ad, null, wholeAd, []);
          updateAd(ad, () => ({ wholeAd: "" }));
        },
        added: onAd.filter(({ scene }) => scene === null).length,
      },
      open: (scene, request) => updateAd(ad, () => ({ opened: { scene, request } })),
      swap,
      setSwap: (swap) => updateAd(ad, () => ({ swap })),
    });
  }
  return {
    byAd,
    noteList: {
      notes: notesInOrder(listed),
      multiAd,
      open: listOpen,
      setOpen: setListOpen,
      change(id, text) {
        setListed((all) =>
          text.trim()
            ? all.map((note) => (note.id === id ? { ...note, text: text.trim() } : note))
            : all.filter((note) => note.id !== id),
        );
      },
      remove: (id) => setListed((all) => all.filter((note) => note.id !== id)),
      clear(sent) {
        const went = new Set(sent);
        const left = listedNow.current.filter((note) => !went.has(note.id));
        setListed((all) => all.filter((note) => !went.has(note.id)));
        if (left.length === 0) setListOpen(false);
        // Every note box, words and files; an untouched suggestion goes once the message is in.
        setEdits(
          (all) =>
            new Map(
              [...all].map(([ad, had]) => [
                ad,
                {
                  ...had,
                  wholeAd: "",
                  typed: new Map(
                    [...had.typed].map(([scene, note]) => [scene, { ...note, text: "" }]),
                  ),
                  attachments: new Map(),
                },
              ]),
            ),
        );
      },
    },
    cards: [...byAd.values()].flatMap((work) => work.cards),
    multiAd,
    waitingOnNotes: [...history.values()].some(({ suggestions }) => suggestions.size > 0),
  };
}
