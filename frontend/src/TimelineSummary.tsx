import type { ActivityVideo } from "./activityApi";
import { ChatLink } from "./ChatLink";
import { sessionTitle } from "./sessionTitle";
import { WatchBar } from "./WatchBar";

/** One line per video: how far they got, and all that was done with it. */
export function VideoLines({
  videos,
  onOpenChat,
}: {
  videos: ActivityVideo[];
  onOpenChat: (sessionId: string) => void;
}) {
  if (videos.length === 0) return null;
  // Two chats can both have a "Finished ad 1".
  const nameChat = new Set(videos.map((one) => one.session?.id)).size > 1;
  return (
    <section className="activity-part">
      <h4>Videos</h4>
      <ul className="activity-videos" aria-label="Videos">
        {videos.map((video) => (
          <VideoLine key={video.key} video={video} nameChat={nameChat} onOpenChat={onOpenChat} />
        ))}
      </ul>
    </section>
  );
}

function VideoLine({
  video,
  nameChat,
  onOpenChat,
}: {
  video: ActivityVideo;
  nameChat: boolean;
  onOpenChat: (sessionId: string) => void;
}) {
  const start = `${video.name}: `;
  const said = video.sentence.startsWith(start)
    ? video.sentence.slice(start.length)
    : video.sentence;
  // The first part says whether they watched it, so it stands out from the rest.
  const [first, ...rest] = said.split(" · ");
  return (
    <li data-kind={video.kind} data-warn={video.warn || undefined}>
      <span className="activity-video-name">
        <strong>{video.name}</strong>
        <WatchBar furthest={video.furthest} length={video.length} />
      </span>
      <span>
        <span className="activity-video-first">{first}</span>
        {rest.length > 0 && ` · ${rest.join(" · ")}`}
      </span>
      {nameChat && video.session && (
        <span className="activity-row-links">
          <ChatLink id={video.session.id} onOpen={onOpenChat}>
            {sessionTitle(video.session, { staff: true })}
            {video.session.hidden && " (deleted)"}
          </ChatLink>
        </span>
      )}
    </li>
  );
}

/** What in the timeline can't be trusted, one line each. */
export function TimelineNotes({ notes }: { notes: string[] }) {
  if (notes.length === 0) return null;
  return (
    <section className="activity-part">
      <h4>Notes</h4>
      <ul className="activity-notes" aria-label="Notes">
        {notes.map((words) => (
          <li key={words}>{words}</li>
        ))}
      </ul>
    </section>
  );
}
