"""python people_shots.py <chat-id> [<chat-id> ...]: each people shot's plan words, starting
picture request and last film request, one block per shot (spec #1809 prototype, Piece 3).

Reads each chat over the app's HTTPS API as the bench set (`/api/sessions/<id>/bench-set/`,
clips left out, taken while working), so it needs ADFORGE_API (https://<SITE_ADDRESS>/api) and
ADFORGE_MACHINE_KEY, as the other scripts here. Runs on plain Python, no Django.

A people shot is a filmed scene that shows a person or part of one and is not a talking scene
(agents/one_agent_note.py:shows_person without Scene.Kind.TALKING). The counts of the gates
are made by reading these blocks; this script counts nothing."""

import gzip
import io
import json
import os
import sys
import tarfile
import urllib.request

B = os.environ.get("ADFORGE_API", "http://127.0.0.1:8000/api").rstrip("/")
KEY = os.environ.get("ADFORGE_MACHINE_KEY", "")
FILM = "film"
_ESCAPES = {"t": "\t", "n": "\n", "r": "\r", "b": "\b", "f": "\f", "v": "\v", "\\": "\\"}


def _field(raw: str) -> str | None:
    if raw == "\\N":
        return None
    out, i = [], 0
    while i < len(raw):
        ch = raw[i]
        if ch == "\\" and i + 1 < len(raw):
            out.append(_ESCAPES.get(raw[i + 1], raw[i + 1]))
            i += 2
        else:
            out.append(ch)
            i += 1
    return "".join(out)


def _rows(members: dict[str, bytes], manifest: dict, table: str) -> list[dict]:
    if table not in manifest["tables"]:
        return []
    columns = manifest["tables"][table]["columns"]
    text = gzip.decompress(members[f"rows/{table}.copy.gz"]).decode()
    return [
        dict(zip(columns, (_field(part) for part in line.split("\t")), strict=False))
        for line in text.splitlines()
        if line
    ]


def _fetch(chat: str) -> tuple[dict, dict[str, bytes]]:
    request = urllib.request.Request(
        f"{B}/sessions/{chat}/bench-set/?clips=0&while_working=1",
        headers={"Authorization": f"Bearer {KEY}"} if KEY else {},
    )
    members: dict[str, bytes] = {}
    with urllib.request.urlopen(request, timeout=600) as answer:
        with tarfile.open(fileobj=io.BytesIO(answer.read()), mode="r") as tar:
            for member in tar.getmembers():
                if member.name == "manifest.json" or member.name.startswith("rows/"):
                    handle = tar.extractfile(member)
                    if handle is not None:
                        members[member.name] = handle.read()
    return json.loads(members["manifest.json"]), members


def _people_shot(scene: dict) -> bool:
    if scene["kind"] in ("talking", "text"):
        return False
    return (
        scene.get("saved_person_in_shot") == "t"
        or scene.get("on_screen") in ("talking", "using")
        or scene.get("person_shown") == "has face"
    )


def _shots(arguments: object) -> list[dict]:
    """Every shot dict with a scene number, wherever the call nests it."""
    found: list[dict] = []
    if isinstance(arguments, dict):
        if "scene" in arguments and "description" in arguments:
            found.append(arguments)
        for value in arguments.values():
            found += _shots(value)
    elif isinstance(arguments, list):
        for value in arguments:
            found += _shots(value)
    return found


def _box(label: str, value: object) -> str:
    if value in (None, "", [], {}):
        return ""
    if not isinstance(value, str):
        value = json.dumps(value, ensure_ascii=False)
    return f"  {label}: {value}\n"


def report(chat: str) -> str:
    manifest, members = _fetch(chat)
    name = next((s["name"] for s in manifest["sessions"] if s["id"] == chat), chat)
    jobs = {
        row["id"]: row
        for row in _rows(members, manifest, "jobs_job")
        if row.get("session_id") in (chat, None)
    }
    # A rewritten plan can leave the old scene rows beside the new: keep the newest per number.
    newest: dict[tuple[str, int], dict] = {}
    for row in _rows(members, manifest, "jobs_scene"):
        if row["job_id"] in jobs:
            key = (row["job_id"], int(row["number"]))
            if key not in newest or int(row["id"]) > int(newest[key]["id"]):
                newest[key] = row
    scenes = list(newest.values())
    by_number = {str(job.get("number")): job_id for job_id, job in jobs.items()}
    calls = sorted(
        (row for row in _rows(members, manifest, "agents_toolcall") if row["session_id"] == chat),
        key=lambda row: int(row["id"]),
    )
    last: dict[tuple[str, str, int], dict] = {}
    edits: dict[tuple[str, int], list] = {}
    for call in calls:
        kind = "film" if call["tool"] == FILM else ""
        if call["tool"] == "write_plan":
            arguments = json.loads(call["arguments"] or "{}")
            job_id = call["job_id"] or by_number.get(str(arguments.get("ad") or 1))
            for n, planned in enumerate(arguments.get("scenes") or [], start=1):
                last[("plan", job_id, n)] = planned
            continue
        if call["tool"] in ("draw_product_shots", "draw_product_shot"):
            arguments = json.loads(call["arguments"] or "{}")
            job_id = call["job_id"] or by_number.get(str(arguments.get("ad") or 1))
            for shot in _shots(arguments):
                last[("drawn", job_id, int(shot["scene"]))] = shot | {"_tool": call["tool"]}
            continue
        if call["tool"] == "edit_scene_picture":
            arguments = json.loads(call["arguments"] or "{}")
            job_id = call["job_id"] or by_number.get(str(arguments.get("ad") or 1))
            if "scene" in arguments:
                edits.setdefault((job_id, int(arguments["scene"])), []).append(
                    arguments.get("change")
                )
            continue
        if call["tool"] in ("draw_scene_picture", "use_shop_photo"):
            arguments = json.loads(call["arguments"] or "{}")
            job_id = call["job_id"] or by_number.get(str(arguments.get("ad") or 1))
            if "scene" in arguments:
                last[("drawn", job_id, int(arguments["scene"]))] = arguments | {
                    "_tool": call["tool"]
                }
            continue
        if not kind:
            continue
        arguments = json.loads(call["arguments"] or "{}")
        # A Producer call names its ad by number (none in a one-ad chat), not always by job.
        job_id = call["job_id"] or by_number.get(str(arguments.get("ad") or 1))
        if job_id in jobs and "scene" in arguments:
            last[(kind, job_id, int(arguments["scene"]))] = arguments | {"_tool": call["tool"]}
    out = [f"=== {name} ({chat})"]
    shots = films = 0
    for job_id, job in sorted(jobs.items(), key=lambda item: int(item[1].get("number") or 0)):
        for scene in sorted(
            (s for s in scenes if s["job_id"] == job_id), key=lambda s: int(s["number"])
        ):
            if not _people_shot(scene):
                continue
            shots += 1
            number = int(scene["number"])
            out.append(f"--- ad {job.get('number')} scene {number} ({scene['kind']})")
            plan = "".join(
                _box(label, scene.get(column))
                for label, column in (
                    ("shows", "shows"),
                    ("purpose", "purpose"),
                    ("usage", "usage"),
                    ("on screen", "on_screen"),
                    ("line", "line"),
                )
            )
            written = last.get(("plan", job_id, number)) or {}
            plan += _box("hands", written.get("hands")) + _box("carries", written.get("carries"))
            out.append("PLAN\n" + plan.rstrip("\n"))
            drawn = last.get(("drawn", job_id, number))
            if drawn:
                out.append(
                    f"PICTURE ({drawn['_tool']})\n"
                    + (
                        _box("description", drawn.get("description"))
                        + _box("on product", drawn.get("on_product"))
                        + _box("method", drawn.get("method"))
                        + _box("around", drawn.get("around"))
                        + _box("place and light", drawn.get("place_and_light"))
                    ).rstrip("\n")
                )
            for change in edits.get((job_id, number), []):
                out.append(f"EDIT\n  change: {change}")
            film = last.get(("film", job_id, number))
            if film:
                films += 1
                out.append(
                    "FILM (last call)\n"
                    + (
                        _box("description", film.get("description"))
                        + _box("camera", film.get("camera"))
                        + _box("actions", film.get("actions"))
                    ).rstrip("\n")
                )
            else:
                out.append("FILM: no film call yet")
    out.append(f"=== {shots} people shots, {films} with a film call")
    return "\n".join(out)


if __name__ == "__main__":
    if len(sys.argv) < 2:
        sys.exit(__doc__)
    for chat in sys.argv[1:]:
        print(report(chat))
        print()
