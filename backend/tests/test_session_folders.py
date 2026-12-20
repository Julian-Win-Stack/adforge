"""Folders for sessions, tested the way the sidebar uses them: make a named folder, move a
session into it and out again, rename the folder, and remove it without losing a session."""

import pytest
from django.contrib.auth.models import User
from django.db import IntegrityError
from django.utils import timezone
from rest_framework.test import APIClient

from adforge import file_store
from agents import page_video_watch
from agents.models import ToolCall
from chat import messages
from chat.models import Attachment, Folder, Message, Session
from gateway.models import ModelCall
from jobs.models import Job, PageVideoWatch, SceneStep
from tests.conftest import signed_in_client

pytestmark = pytest.mark.django_db


def _folder(api: APIClient, name: str) -> str:
    made = api.post("/api/folders/", {"name": name}, format="json")
    assert made.status_code == 201, made.json()
    return str(made.json()["id"])


def _session(api: APIClient) -> str:
    return str(api.post("/api/sessions/", {}, format="json").json()["id"])


def test_a_new_folder_is_listed_with_its_name(api: APIClient) -> None:
    folder = _folder(api, "Round 15")

    listed = api.get("/api/folders/").json()

    assert [(one["id"], one["name"]) for one in listed] == [(folder, "Round 15")]


def test_a_folder_name_is_trimmed_and_cannot_be_blank(api: APIClient) -> None:
    assert api.post("/api/folders/", {"name": "  Round 2  "}, format="json").json()["name"] == (
        "Round 2"
    )

    blank = api.post("/api/folders/", {"name": "   "}, format="json")

    assert blank.status_code == 400
    assert api.get("/api/folders/").json()[0]["name"] == "Round 2"


def test_two_folders_cannot_share_a_name(api: APIClient) -> None:
    _folder(api, "Round 3")

    again = api.post("/api/folders/", {"name": "round 3"}, format="json")

    assert again.status_code == 400
    assert "Round 3" in str(again.json())


def test_a_session_moves_into_a_folder_and_back_out(api: APIClient) -> None:
    folder = _folder(api, "Round 4")
    session = _session(api)

    moved = api.patch(f"/api/sessions/{session}/", {"folder": folder}, format="json")

    assert moved.status_code == 200
    assert moved.json()["folder"] == folder
    assert api.get("/api/sessions/").json()[0]["folder"] == folder

    out = api.patch(f"/api/sessions/{session}/", {"folder": None}, format="json")

    assert out.json()["folder"] is None


def test_moving_a_session_keeps_its_name(api: APIClient) -> None:
    folder = _folder(api, "Round 5")
    session = _session(api)
    api.patch(f"/api/sessions/{session}/", {"name": "Mug ad"}, format="json")

    moved = api.patch(f"/api/sessions/{session}/", {"folder": folder}, format="json")

    assert moved.json()["name"] == "Mug ad"


def test_a_session_cannot_move_into_a_folder_that_isnt_there(api: APIClient) -> None:
    session = _session(api)

    moved = api.patch(
        f"/api/sessions/{session}/",
        {"folder": "00000000-0000-0000-0000-000000000000"},
        format="json",
    )

    assert moved.status_code == 400
    assert api.get("/api/sessions/").json()[0]["folder"] is None


def test_a_change_to_a_session_has_to_say_what_changes(api: APIClient) -> None:
    session = _session(api)

    assert api.patch(f"/api/sessions/{session}/", {}, format="json").status_code == 400


def test_a_folder_can_be_renamed(api: APIClient) -> None:
    folder = _folder(api, "Rnd 6")

    renamed = api.patch(f"/api/folders/{folder}/", {"name": "Round 6"}, format="json")

    assert renamed.status_code == 200
    assert api.get("/api/folders/").json()[0]["name"] == "Round 6"


def test_a_folder_can_keep_its_own_name_in_other_letters(api: APIClient) -> None:
    folder = _folder(api, "round 7")

    renamed = api.patch(f"/api/folders/{folder}/", {"name": "Round 7"}, format="json")

    assert renamed.status_code == 200


def test_a_folder_cannot_be_renamed_to_another_folders_name(api: APIClient) -> None:
    _folder(api, "Round 8")
    other = _folder(api, "Round 9")

    renamed = api.patch(f"/api/folders/{other}/", {"name": "Round 8"}, format="json")

    assert renamed.status_code == 400


def test_removing_a_folder_keeps_its_sessions_outside_any_folder(api: APIClient) -> None:
    folder = _folder(api, "Round 10")
    session = _session(api)
    api.patch(f"/api/sessions/{session}/", {"folder": folder}, format="json")

    removed = api.delete(f"/api/folders/{folder}/")

    assert removed.status_code == 204
    assert api.get("/api/folders/").json() == []
    [kept] = api.get("/api/sessions/").json()
    assert (kept["id"], kept["folder"]) == (session, None)


def test_deleting_a_session_hides_its_chat_and_ad_until_restored(api: APIClient) -> None:
    session = Session.objects.get(pk=_session(api))
    job = Job.start(session, product_url="https://shop.example/mug", target_seconds=None)
    url = f"/api/sessions/{session.pk}/"

    assert api.delete(url).status_code == 204
    assert api.get("/api/sessions/").json() == []
    for method, tail in [
        ("GET", ""),
        ("PATCH", ""),
        ("DELETE", ""),
        ("GET", "messages/"),
        ("POST", "messages/"),
        ("PATCH", "messages/1/"),
        ("DELETE", "messages/1/"),
        ("POST", "pause/"),
        ("POST", "copy/"),
        ("GET", "scenes/"),
        ("POST", "scenes/1/use/"),
        ("POST", "scenes/1/check/"),
        ("GET", "warnings/"),
        ("POST", "plan-cards/1/answer/"),
        ("POST", "plan-cards/1/gift-box/"),
        ("DELETE", "plan-cards/1/gift-box/"),
    ]:
        assert api.generic(method, f"{url}{tail}").status_code == 404, (method, tail)
    assert api.get(f"/api/jobs/{job.pk}/").status_code == 404

    session.refresh_from_db()
    assert session.deleted_at is not None
    assert session.jobs.get().pk == job.pk
    session.deleted_at = None
    session.save(update_fields=["deleted_at"])
    assert api.get(url).status_code == 200
    assert api.get(f"/api/jobs/{job.pk}/").status_code == 200


@pytest.mark.parametrize("running", ["producer", "scene step", "page video watch"])
def test_a_session_cannot_be_deleted_while_it_is_working(api: APIClient, running: str) -> None:
    session = Session.objects.get(pk=_session(api))
    job = Job.start(session, product_url="https://shop.example/mug", target_seconds=None)
    if running == "producer":
        session.producer_running = True
        session.save(update_fields=["producer_running"])
    elif running == "scene step":
        scene = job.scenes.create(number=1, line="This is my mug.")
        call = ToolCall.objects.create(
            session=session,
            job=job,
            agent="producer",
            tool="make_scene",
            call_id="scene",
            arguments={},
        )
        scene.steps.create(kind=SceneStep.Kind.DRAW_SCENE_PICTURE, tool_call=call, line=scene.line)
    else:
        job.product.page_html_key = "accepted.html"
        job.product.save(update_fields=["page_html_key"])
        PageVideoWatch.objects.create(
            job=job, product=job.product, page_key="accepted.html", page_url=job.product.product_url
        )

    refused = api.delete(f"/api/sessions/{session.pk}/")

    assert refused.status_code == 409
    assert refused.json()["detail"] == (
        "This session is still making an ad. Pause it first, then delete it once the running "
        "steps have finished."
    )
    assert api.get(f"/api/sessions/{session.pk}/").status_code == 200
    assert api.get(f"/api/sessions/{session.pk}/").json()["messages"] == []
    assert [
        warning["kind"] for warning in api.get(f"/api/sessions/{session.pk}/warnings/").json()
    ] == ["delete_refused"]


@pytest.mark.parametrize("queued", [True, False])
def test_only_a_queued_watch_can_stay_parked_when_a_paused_session_is_deleted(
    api: APIClient, queued: bool
) -> None:
    session = Session.objects.get(pk=_session(api))
    session.paused_at = timezone.now()
    session.save(update_fields=["paused_at"])
    job = Job.start(session, product_url="https://shop.example/mug", target_seconds=None)
    job.product.page_html_key = "accepted.html"
    job.product.save(update_fields=["page_html_key"])
    watch = PageVideoWatch.objects.create(
        job=job,
        product=job.product,
        page_key="accepted.html",
        page_url=job.product.product_url,
        status=PageVideoWatch.Status.QUEUED if queued else PageVideoWatch.Status.RUNNING,
    )
    url = f"/api/sessions/{session.pk}/"

    deleted = api.delete(url)

    if queued:
        assert deleted.status_code == 204
        assert api.get(url).status_code == 404
        page_video_watch.run(watch.pk)
        watch.refresh_from_db()
        assert watch.status == PageVideoWatch.Status.QUEUED
    else:
        assert deleted.status_code == 409
        assert api.get(url).status_code == 200


def test_deleting_a_folder_hides_all_its_sessions(api: APIClient) -> None:
    folder = _folder(api, "Round 15")
    first, second, loose = (_session(api) for _ in range(3))
    for member in [first, second]:
        assert (
            api.patch(f"/api/sessions/{member}/", {"folder": folder}, format="json").status_code
            == 200
        )

    assert api.delete(f"/api/folders/{folder}/?sessions=delete").status_code == 204

    assert api.get("/api/folders/").json() == []
    assert [session["id"] for session in api.get("/api/sessions/").json()] == [loose]
    assert Session.objects.filter(pk__in=[first, second], deleted_at__isnull=False).count() == 2


def test_deleting_a_folder_with_a_running_session_changes_nothing(api: APIClient) -> None:
    folder = _folder(api, "Round 16")
    idle, busy = _session(api), _session(api)
    for member, name in [(idle, "Mug ad"), (busy, "Kettle ad")]:
        assert (
            api.patch(
                f"/api/sessions/{member}/", {"folder": folder, "name": name}, format="json"
            ).status_code
            == 200
        )
    Session.objects.filter(pk=busy).update(producer_running=True)

    refused = api.delete(f"/api/folders/{folder}/?sessions=delete")

    assert refused.status_code == 409
    assert refused.json()["detail"] == (
        "Kettle ad is still making an ad. Pause it first, then delete the folder once the "
        "running steps have finished."
    )
    assert api.get("/api/folders/").json()[0]["id"] == folder
    assert {session["id"]: session["folder"] for session in api.get("/api/sessions/").json()} == {
        idle: folder,
        busy: folder,
    }
    assert api.get(f"/api/sessions/{idle}/warnings/").json() == []
    assert [warning["kind"] for warning in api.get(f"/api/sessions/{busy}/warnings/").json()] == [
        "delete_refused"
    ]


@pytest.mark.parametrize("delete_source", [True, False])
def test_deleting_either_session_keeps_the_other_and_its_shared_file(
    api: APIClient, delete_source: bool
) -> None:
    original = Session.objects.get(pk=_session(api))
    file = file_store.save(f"sessions/{original.pk}/photo.png", b"existing photo")
    messages.add(
        original,
        role=Message.Role.USER,
        text="Use this photo.",
        carrying=[messages.AttachedFile(Attachment.Kind.PICTURE, file)],
    )
    receipt = ModelCall.objects.create(
        session=original,
        purpose="produce",
        provider="openai",
        model="test-model",
        attempt=1,
        handoff={},
        outcome=ModelCall.Outcome.SUCCEEDED,
        cost_usd="0.1",
        duration_ms=10,
    )
    copied = api.post(f"/api/sessions/{original.pk}/copy/")
    assert copied.status_code == 201
    original_id, copy_id = str(original.pk), copied.json()["id"]
    deleted, kept = (original_id, copy_id) if delete_source else (copy_id, original_id)

    assert api.delete(f"/api/sessions/{deleted}/").status_code == 204

    shown = api.get(f"/api/sessions/{kept}/").json()["messages"][0]
    assert shown["text"] == "Use this photo."
    assert shown["attachments"][0]["url"] == file_store.url(file)
    assert file_store.read(file) == b"existing photo"
    assert ModelCall.objects.filter(pk=receipt.pk, session=original, cost_usd="0.1").exists()


def test_a_folder_that_isnt_there_says_so(api: APIClient) -> None:
    missing = "00000000-0000-0000-0000-000000000000"

    assert api.patch(f"/api/folders/{missing}/", {"name": "x"}, format="json").status_code == 404
    assert api.delete(f"/api/folders/{missing}/").status_code == 404


def test_a_name_taken_while_the_folder_was_being_made_is_refused_not_a_crash(
    api: APIClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    # As when two tabs make "Round 3" at once: both pass the check, the database refuses one.
    def taken(*args: object, **kwargs: object) -> None:
        raise IntegrityError("folder_name_unique_any_case")

    monkeypatch.setattr("chat.models.Folder.save", taken)

    made = api.post("/api/folders/", {"name": "Round 3"}, format="json")

    assert made.status_code == 400
    assert made.json() == {"name": ["There's already a folder called Round 3."]}


def _folder_in(api: APIClient, name: str, parent: str) -> str:
    made = api.post("/api/folders/", {"name": name, "parent": parent}, format="json")
    assert made.status_code == 201, made.json()
    assert made.json()["parent"] == parent
    return str(made.json()["id"])


def test_a_folder_goes_inside_another_and_moves_out_again(api: APIClient) -> None:
    outer = _folder(api, "December")
    inner = _folder_in(api, "Round 1", outer)
    loose = _folder(api, "Round 2")

    moved = api.patch(f"/api/folders/{loose}/", {"parent": inner}, format="json")

    assert moved.status_code == 200
    parents = {one["id"]: one["parent"] for one in api.get("/api/folders/").json()}
    assert parents == {outer: None, inner: outer, loose: inner}
    assert api.patch(f"/api/folders/{loose}/", {"parent": None}, format="json").status_code == 200
    assert api.get("/api/folders/").json()[2]["parent"] is None


def test_the_same_name_is_fine_in_another_folder_but_not_twice_in_one(api: APIClient) -> None:
    first, second = _folder(api, "December"), _folder(api, "January")
    _folder_in(api, "Round 1", first)
    _folder_in(api, "Round 1", second)

    again = api.post("/api/folders/", {"name": "round 1", "parent": first}, format="json")

    assert again.status_code == 400
    assert again.json() == {"name": ["There's already a folder called Round 1 in December."]}


def test_moving_a_folder_where_its_name_is_taken_is_refused(api: APIClient) -> None:
    outer = _folder(api, "December")
    _folder_in(api, "Round 1", outer)
    other = _folder(api, "Round 1")

    moved = api.patch(f"/api/folders/{other}/", {"parent": outer}, format="json")

    assert moved.status_code == 400
    assert api.get("/api/folders/").json()[2]["parent"] is None


def test_a_folder_cannot_go_inside_itself_or_a_folder_inside_it(api: APIClient) -> None:
    outer = _folder(api, "December")
    inner = _folder_in(api, "Round 1", outer)
    deepest = _folder_in(api, "Shop A", inner)

    for target in [outer, deepest]:
        moved = api.patch(f"/api/folders/{outer}/", {"parent": target}, format="json")
        assert moved.status_code == 400
        assert moved.json() == {
            "parent": ["A folder can't go inside itself or a folder inside it."]
        }
    assert api.get("/api/folders/").json()[0]["parent"] is None


def test_a_folder_cannot_go_inside_someone_elses(api: APIClient) -> None:
    someone = User.objects.create(username="someone@shop.test", email="someone@shop.test")
    theirs = str(
        signed_in_client(someone)
        .post("/api/folders/", {"name": "Theirs"}, format="json")
        .json()["id"]
    )

    made = api.post("/api/folders/", {"name": "Mine", "parent": theirs}, format="json")

    assert made.status_code == 400


def test_removing_a_folder_moves_what_was_inside_up_one_level(api: APIClient) -> None:
    outer = _folder(api, "December")
    middle = _folder_in(api, "Round 1", outer)
    inner = _folder_in(api, "Shop A", middle)
    clash = _folder_in(api, "Shop B", middle)
    _folder_in(api, "Shop B", outer)
    session = _session(api)
    api.patch(f"/api/sessions/{session}/", {"folder": middle}, format="json")

    assert api.delete(f"/api/folders/{middle}/").status_code == 204

    left = {one["id"]: (one["name"], one["parent"]) for one in api.get("/api/folders/").json()}
    assert left[inner] == ("Shop A", outer)
    assert left[clash] == ("Shop B 2", outer)
    assert middle not in left
    assert api.get("/api/sessions/").json()[0]["folder"] == outer


def test_deleting_a_folder_hides_the_sessions_in_every_folder_inside_it(
    api: APIClient,
) -> None:
    outer = _folder(api, "December")
    inner = _folder_in(api, "Round 1", outer)
    top, nested, loose = (_session(api) for _ in range(3))
    api.patch(f"/api/sessions/{top}/", {"folder": outer}, format="json")
    api.patch(f"/api/sessions/{nested}/", {"folder": inner}, format="json")

    assert api.delete(f"/api/folders/{outer}/?sessions=delete").status_code == 204

    assert api.get("/api/folders/").json() == []
    assert [session["id"] for session in api.get("/api/sessions/").json()] == [loose]


def test_deleting_a_folder_is_refused_when_a_folder_inside_it_is_making_an_ad(
    api: APIClient,
) -> None:
    outer = _folder(api, "December")
    inner = _folder_in(api, "Round 1", outer)
    busy = _session(api)
    api.patch(f"/api/sessions/{busy}/", {"folder": inner, "name": "Kettle ad"}, format="json")
    Session.objects.filter(pk=busy).update(producer_running=True)

    refused = api.delete(f"/api/folders/{outer}/?sessions=delete")

    assert refused.status_code == 409
    assert len(api.get("/api/folders/").json()) == 2


def test_a_folder_cannot_go_inside_a_folder_of_another_account(api: APIClient) -> None:
    staff = User.objects.create(username="staff@shop.test", email="staff@shop.test", is_staff=True)
    old = Folder.objects.create(name="Before accounts", owner=None)

    made = signed_in_client(staff).post(
        "/api/folders/", {"name": "Mine", "parent": str(old.pk)}, format="json"
    )

    assert made.status_code == 400
    assert made.json() == {"parent": ["A folder can only go inside a folder of the same account."]}


def test_a_name_taken_while_a_folder_was_moved_names_the_place(
    api: APIClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    outer = _folder(api, "December")
    other = _folder(api, "Round 1")

    def taken(*args: object, **kwargs: object) -> None:
        raise IntegrityError("folder_name_unique_per_place_any_case")

    monkeypatch.setattr("chat.models.Folder.save", taken)

    moved = api.patch(f"/api/folders/{other}/", {"parent": outer}, format="json")

    assert moved.status_code == 400
    assert moved.json() == {"name": ["There's already a folder called Round 1 in December."]}


def test_an_imported_chat_goes_in_a_top_folder_not_a_same_named_one_inside() -> None:
    from chat.session_import import _settled
    from tests.conftest import shop_owner

    owner = shop_owner()
    december = Folder.objects.create(name="December", owner=owner)
    Folder.objects.create(name="Round 15", owner=owner, parent=december)
    session = Session.objects.create(owner=owner)

    _settled(session, owner, "Round 15")

    assert session.folder is not None
    assert (session.folder.name, session.folder.parent) == ("Round 15", None)
