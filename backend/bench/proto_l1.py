"""PROTOTYPE level 1: redo one product shot's starting picture from its newest
draw_product_shot call, N tries side by side, with start_from set by hand (branch) or not
(the main path: no other line of the step changed). Never merged.

    uv run python -m bench.proto_l1 <session> <ad> <scene> <photo|0> <label> <times> <out>"""

import json
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import django

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "adforge.settings")
django.setup()

from django.db import connection  # noqa: E402

from adforge import file_store  # noqa: E402
from agents.one_agent_scenes import PRODUCT_SHOT_TOOL  # noqa: E402
from bench import copies, redo, run_folder  # noqa: E402
from chat import session_copy  # noqa: E402
from chat.models import Session  # noqa: E402
from jobs.models import ProducedItem  # noqa: E402


def main() -> None:
    # A redo of an old fix round is not a new owner message: the once-per-message guard
    # would refuse it. Off for both sides alike.
    from agents import one_agent_changes

    one_agent_changes.pending_filing = lambda *args, **kwargs: None  # type: ignore[assignment]
    session_id, ad, scene, photo, label, times, out = sys.argv[1:8]
    ad, scene, photo, times = int(ad), int(scene), int(photo), int(times)
    session = Session.objects.get(pk=session_id)
    saved = (
        ProducedItem.objects.filter(
            job__session=session,
            job__number=ad,
            scene__number=scene,
            kind=ProducedItem.Kind.STARTING_PICTURE,
            step__tool_call__tool=PRODUCT_SHOT_TOOL,
        )
        .order_by("-pk")
        .first()
    )
    assert saved is not None, "no draw_product_shot picture"
    folder = Path(out) / label
    folder.mkdir(parents=True, exist_ok=True)
    file_store_name = Path(saved.file).suffix or ".png"
    (folder / f"saved{file_store_name}").write_bytes(file_store.read(saved.file))
    calls = run_folder.CallsMade()
    started = time.monotonic()
    original_call_again = redo._call_again

    def call_again(template, arguments=None):  # type: ignore[no-untyped-def]
        arguments = dict(arguments or template.arguments)
        arguments.setdefault("one_step_because", redo.SAVED_BEFORE_THE_BOX)
        if photo:
            arguments["start_from"] = photo
        again = original_call_again(template, arguments)
        # An older call's turn stamp is from before later pauses: it would read as cut.
        type(again).objects.filter(pk=again.pk).update(turn_stamp=None)
        again.turn_stamp = None
        return again

    redo._call_again = call_again
    made_copies: list[str] = []

    def one(number: int) -> dict:
        result: dict = {"try": number}
        try:
            with calls.watching():
                copy = session_copy.copy(session)
                made_copies.append(str(copy.pk))
                redo._hidden_from_workers(copy)
                made = redo._redo_once(copy, saved, "picture")
                name = f"try{number}.png"
                (folder / name).write_bytes(file_store.read(made.file))
                result.update(
                    file=name,
                    check=(made.ruling or {}).get("status"),
                    product_same=((made.ruling or {}).get("answers") or {})
                    .get("product_same", {})
                    .get("verdict"),
                    prompt=made.text,
                    start_from=((made.sent or {}).get("form") or {}).get("start_from"),
                )
        except Exception as error:
            result["error"] = repr(error)[:500]
        finally:
            connection.close()
        return result

    try:
        with redo._steps_worked_here(), ThreadPoolExecutor(max_workers=times) as pool:
            tries = list(pool.map(one, range(1, times + 1)))
    finally:
        for copy_id in made_copies:
            try:
                copies.delete(Session.objects.get(pk=copy_id))
            except Exception:
                pass
    summary = {
        "session": session_id, "ad": ad, "scene": scene, "photo": photo, "label": label,
        "saved_picture": saved.pk, "cost_usd": calls.cost_usd(),
        "seconds": round(time.monotonic() - started), "tries": tries,
    }
    (folder / "run.json").write_text(json.dumps(summary, indent=1, ensure_ascii=False, default=str))
    print(label, "cost", summary["cost_usd"], "secs", summary["seconds"],
          [t.get("check") or t.get("error", "")[:80] for t in tries])


if __name__ == "__main__":
    main()
