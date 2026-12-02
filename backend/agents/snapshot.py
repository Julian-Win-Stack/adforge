"""The ad as it stands (spec #247 point 15): a compact snapshot of the ad, given to the producer
last on every turn, so it knows the ad's state however much of its conversation is folded:
the plan, and per scene its versions and what each clip was sent. The producer
reads any part in full with its read_ad tool (`scene_in_full`).

Built from the rows each time; a turn paid for before a worker stopped is matched without
it (gateway._answered_before), as work running meanwhile may have changed it."""

from collections import Counter
from collections.abc import Sequence

from django.db.models import Q
from django.utils import timezone

from chat.messages import chat_pictures, owner_photo_number
from chat.models import Attachment, Message, Session
from jobs import ad_words, product_card, work
from jobs.library import PictureRef, SentList, sent_list_of
from jobs.models import PICTURE_PLAN_CHOICES, Job, ProducedItem, Product, Scene, SceneStep
from jobs.scene_paths import describe_planned_scene, is_silent

from . import playbooks
from .page_for_producer import PAGE_HEADING, page_words
from .plan_tools import failed_shots
from .scene_agent import NO_USABLE_CLIP
from .scene_agent.keep_clip import clean_section_words

# How the snapshot begins, so the producer reads it as the app's and knows what it is.
AD_AS_IT_STANDS = (
    "From the app, not the shop owner: the ad as it stands now, given last on every turn. Your "
    "oldest tool calls may be folded to one line each; read_ad gives any part of the ad in "
    "full, and read_earlier_call the whole answer of a folded call."
)


def ad_as_it_stands(session: Session, read_up_to: int) -> str:
    """Today's date, the shared page and Product card, and the work kept for each ad."""
    today = f"Today's date: {timezone.localdate().isoformat()}."
    jobs = list(session.jobs.select_related("product").order_by("number"))
    pictures = _chat_picture_list(session, read_up_to, multi=len(jobs) > 1)
    plans = [(job, list(job.scenes.order_by("number"))) for job in jobs]
    # The first tool answer that shows the page starts planning. Its full result stays
    # on the row after folding. Keep the recipe and brief through music creation,
    # including when the planning checks have already passed.
    planning = (
        (playbooks.read("planning"), playbooks.read("starting-guide"), playbooks.read("ad-types"))
        if (
            not plans
            or any(
                not scenes
                or job.status in (Job.Status.PAGE_READ, Job.Status.PLANNED)
                or (
                    job.status == Job.Status.READY_TO_RENDER
                    and (job.chosen_plan or {}).get("idea")
                    and not job.produced.filter(
                        kind__in=(ProducedItem.Kind.MUSIC, ProducedItem.Kind.FINISHED_AD)
                    ).exists()
                )
                for job, scenes in plans
            )
        )
        and session.tool_calls.filter(
            Q(read_up_to__isnull=True) | Q(read_up_to__lte=read_up_to),
            tool__in=("read_page", "see_page", "use_photos"),
            result__contains=f"\n\n{PAGE_HEADING}",
        ).exists()
        else ()
    )
    multi = len(plans) > 1
    product = jobs[0].product if jobs else Product.objects.filter(session=session).first()
    shared = []
    if product is not None:
        if product.page_text and len(jobs) != 1:
            shared.extend(page_words(product))
        if card := product_card.for_producer(product):
            shared.append(card)
    if not multi and not any(scenes for _, scenes in plans):
        words = _words_page_status(jobs[0]) if jobs else ""
        sections = (today, "\n".join(shared), *planning, words, pictures)
        return "\n\n".join(section for section in sections if section)
    lines = [AD_AS_IT_STANDS, today, *shared]
    edit_pending = False
    for job, scenes in plans:
        title = _idea_title(job)
        if multi:
            lines.append(f"\nAd {job.number}" + (f" ({title})" if title else ""))
        elif title:
            lines.append(f"Idea: {title}.")
        lines.append(_words_page_status(job))
        if not scenes:
            lines.append("The plan has not been written yet.")
            continue
        lines.append(f"The plan: {len(scenes)} scenes.")
        lines += [_planned(scene) for scene in scenes]
        versions = [(scene, work.versions(scene)) for scene in scenes]
        for scene, found in versions:
            if scene.kind != Scene.Kind.TEXT:
                lines.append(f"Scene {scene.number}: {_versions(found)}")
        if (job.chosen_plan or {}).get("idea"):
            lines.extend(_shot_recovery(job, scenes, read_up_to=read_up_to))
        if multi and (finished := work.latest(job, ProducedItem.Kind.FINISHED_AD)):
            lines.append(f"The latest joined ad is version {finished.version}.")
        edit_pending = edit_pending or _edit_pending(session, job, versions)
    edit = (playbooks.read("edit"),) if edit_pending else ()
    sections = ("\n".join(lines), *planning, *edit, pictures)
    return "\n\n".join(section for section in sections if section)


def _shot_recovery(job: Job, scenes: Sequence[Scene], *, read_up_to: int) -> list[str]:
    """Keep the failed attempts and the shots they affected in view through delivery."""
    failures = list(failed_shots(job).select_related("scene"))
    if not failures:
        return []
    joined = job.produced.filter(kind=ProducedItem.Kind.FINISHED_AD).order_by("version").first()
    if joined is not None:
        session_id = job.session_id
        if (
            session_id is not None
            and not (joined.end_card or {}).get("awaiting_initial_review")
            and Message.objects.filter(
                session_id=session_id,
                role=Message.Role.USER,
                seq__lte=read_up_to,
                created_at__gt=joined.created_at,
            ).exists()
        ):
            return []
        failures = [
            step
            for step in failures
            if step.finished_at is not None and step.finished_at <= joined.created_at
        ]
        if not failures:
            return []
    lines = ["First-build shot recovery:"]
    attempts: Counter[int] = Counter()
    latest: dict[int, SceneStep] = {}
    for step in failures:
        attempts[step.scene_id] += 1
        latest[step.scene_id] = step
        count = attempts[step.scene_id]
        attempt = "original shot" if count == 1 else f"replacement {count - 1}"
        result = step.result if joined is None else step.result.partition(NO_USABLE_CLIP)[0].strip()
        lines.append(f"- Scene {step.scene.number}, {attempt}: {step.shows} {result}")
    if joined is not None:
        return lines
    for scene in scenes:
        failed = latest.get(scene.pk)
        if failed is None:
            continue
        if scene.kind == Scene.Kind.TEXT:
            lines.append(f"Scene {scene.number}: Use its named shop photo and animated words.")
            continue
        if (
            scene.status != Scene.Status.PLANNED
            or scene.steps.filter(
                kind=SceneStep.Kind.SCENE_AGENT, status=SceneStep.Status.RUNNING
            ).exists()
        ):
            continue
        count = attempts[scene.pk]
        if count >= 3:
            next_step = (
                "Use edit_scene to make this slot text-only at the same duration. Name its "
                "shop photo and animated words in shows."
            )
        elif failed.shows != scene.shows or any(
            failed.plan_choices.get(field) != getattr(scene, field)
            for field in PICTURE_PLAN_CHOICES
        ):
            next_step = f"Replacement {count} is planned. Film it once."
        else:
            next_step = f"Plan and film replacement {count} with a different shot."
        lines.append(f"Scene {scene.number}: {next_step}")
    return lines


def _words_page_status(ad: Job) -> str:
    page = ad.words_page
    detail = "none"
    if page:
        detail = f"saved, {page['end_card_seconds']:g}-second end card"
        joined = work.latest(ad, ProducedItem.Kind.FINISHED_AD)
        if joined is None or (joined.end_card or {}).get("words_page") != page["layer"]:
            detail += ", needs a new join"
    return f"Ad {ad.number}'s words page: {detail}. {ad_words.assets_for(ad).describe()}"


def _chat_picture_list(session: Session, read_up_to: int, *, multi: bool) -> str:
    """Name the chat pictures with the numbers make_picture accepts, even after a fold."""
    lines = []
    for number, picture in chat_pictures(session, through=read_up_to).items():
        if picture.message.role == Message.Role.USER:
            origin = f"owner photo {owner_photo_number(picture)}"
        elif picture.scene is not None:
            origin = f"scene {picture.scene}"
            if multi and (ad := picture.ad or picture.message.step_ad) is not None:
                origin = f"Ad {ad}, {origin}"
            if picture.version:
                origin += f", {picture.version}"
        else:
            origin = "posted by the app"
        lines.append(f"Chat picture {number}: {origin}, message {picture.message.seq}.")
    return "\n".join(["From the app, pictures available as references:", *lines]) if lines else ""


def _idea_title(job: Job) -> str:
    chosen = job.chosen_plan or {}
    idea = chosen.get("idea")
    if isinstance(idea, dict) and isinstance(title := idea.get("title"), str):
        return title
    owner_idea = chosen.get("owner_idea")
    return owner_idea if isinstance(owner_idea, str) else ""


def _edit_pending(
    session: Session, job: Job, versions: Sequence[tuple[Scene, list[work.Version]]]
) -> bool:
    """All clips are ready and their edit is still to be delivered."""
    cuts: list[tuple[int | None, str, list[float] | None, float | None]] = []
    for scene, found in versions:
        if scene.status != Scene.Status.FINISHED:
            return False
        if scene.kind == Scene.Kind.TEXT:
            assert scene.seconds is not None
            cuts.append((None, "", None, round(scene.seconds, 3)))
            continue
        clip = next((version.clip for version in reversed(found) if version.clip), None)
        if clip is None:
            return False
        window = work.clip_window(scene, clip.pk)
        cuts.append(
            (
                clip.pk,
                "" if job.words_page else scene.overlay,
                list(window) if window is not None else None,
                None,
            )
        )

    ad = work.latest(job, ProducedItem.Kind.FINISHED_AD)
    if (
        ad is None
        or not Attachment.objects.filter(
            message__session=session, message__role=Message.Role.AGENT, file=ad.file
        ).exists()
    ):
        return True
    if cuts != [
        (
            cut["clip"],
            cut.get("overlay") or "",
            cut.get("window"),
            round(cut["end"] - cut["start"], 3) if cut["clip"] is None else None,
        )
        for cut in ad.cuts
    ]:
        return True
    music = work.latest(job, ProducedItem.Kind.MUSIC)
    if music is not None and ad.made_from_id != music.pk:
        return True
    if job.words_page:
        return (ad.end_card or {}).get("words_page") != ad_words.layer_of(job.words_page)
    return bool(job.end_card and (ad.end_card or {}).get("card") != job.end_card)


def scene_in_full(scene: Scene) -> str:
    """Everything kept of a scene: its plan, each version, and each clip's whole sent list."""
    lines = [f"Scene {scene.number} ({scene.status}). {_planned(scene)}"]
    if scene.kind == Scene.Kind.TEXT:
        return lines[0]
    found = work.versions(scene)
    if not found:
        lines.append("No version made yet.")
    for version in found:
        lines.append(f"{version.label}: {_made(version)}.")
        sent = sent_list_of(version.clip) if version.clip is not None else None
        if sent is not None:
            lines += _sent_in_full(sent)
    running = scene.steps.filter(status=SceneStep.Status.RUNNING).values_list("kind", flat=True)
    if running:
        lines.append(f"Being made now: {', '.join(running)}.")
    return "\n".join(lines)


def _planned(scene: Scene) -> str:
    if scene.on_screen:
        return describe_planned_scene(scene)
    if is_silent(scene):
        plan = scene.silent or {}
        return (
            f"{scene.number}. [silent, {plan.get('seconds')} s, from library item "
            f"{plan.get('photo')}, {plan.get('move')}] Shows: {scene.shows}"
            + (f' Overlay: "{scene.overlay}".' if scene.overlay else "")
        )
    return (
        f"{scene.number}. {scene.line}"
        + (f" (Shows, while the voice says it: {scene.shows})" if scene.shows else "")
        + (f' Overlay: "{scene.overlay}".' if scene.overlay else "")
    )


def _versions(found: Sequence[work.Version]) -> str:
    if not found:
        return "no version yet."
    return (
        "; ".join(f"{version.label} ({_made(version)}{_sent(version)})" for version in found) + "."
    )


def _made(version: work.Version) -> str:
    made = [name for name, item in (("picture", version.picture), ("clip", version.clip)) if item]
    description = " and ".join(made) if made else "nothing shown yet"
    clip = version.clip
    if clip is not None and "clean_section" in (clip.ruling or {}):
        description += f"; {clean_section_words(clip).rstrip('.')}"
    return description


def _sent(version: work.Version) -> str:
    """What the version's clip was sent, compactly: its pictures by library number, its
    pieces, and what was left out."""
    sent = sent_list_of(version.clip) if version.clip is not None else None
    if sent is None:
        return ""
    said = f"; its clip was sent library items {', '.join(_named(each) for each in sent.pictures)}"
    if sent.pieces:
        said += ", page video pieces " + ", ".join(
            f"video {piece.video} moment {piece.moment}" for piece in sent.pieces
        )
    if sent.left_out:
        said += "; left out: " + ", ".join(
            f"library item {each.library_number}" if each.library_number else _named(each)
            for each in sent.left_out
        )
    return said


def _named(picture: PictureRef) -> str:
    if picture.library_number is not None:
        return str(picture.library_number)
    return "the room alone" if picture.drawn == "room" else "the person in the room"


def _sent_in_full(sent: SentList) -> list[str]:
    lines = [f"Its clip was sent, in {sent.colour}:"]
    for each in sent.pictures:
        what = f", for {each.for_}" if each.for_ else ""
        lines.append(f"Image {each.image} (tier {each.tier}{what}): {each.label}")
    for piece in sent.pieces:
        trim = f" ({piece.trim})" if piece.trim else ""
        lines.append(
            f"Video {piece.number}: page video {piece.video}, moment {piece.moment}, "
            f"{piece.start:g}-{piece.end:g} s{trim}"
        )
    lines += [f"Left out: {each.label} (tier {each.tier})" for each in sent.left_out]
    lines += [
        f"Recolour of library item {each.of} to {each.colour}: {each.outcome}"
        for each in sent.recolours
    ]
    lines.append(f"Its prompt: {sent.prompt}")
    return lines


def ad_in_full(job: Job, plan: str) -> str:
    """The whole ad: its `plan` as the producer is told it, then every scene in full."""
    return "\n\n".join([plan, *(scene_in_full(scene) for scene in job.scenes.order_by("number"))])
