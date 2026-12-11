"""Every warning the app posted in a run's chats, so a fallback is never missed.

Julian (2026-10-15): the photo picker found nothing on the phone case page and the app fell
back to the page's declared photos; the app said so in the chat, but no run script read the
chats, so nobody knew. Run this at the end of EVERY test run, before grading, and put its
output in the run notes and in the reply to Julian.

  python ad_warnings.py <run-dir>/ads.json [out.md]

run.py writes ads.json as a mapping from ad keys to session IDs. The running app's session
warnings API includes every fallback and failure it recorded. The chat shows the shop owner
only notices they can act on (Oct 30 2026, spec #272). The report lists red warnings (level
"problem") in order with their kinds and groups grey warnings (level "info") separately.
A red chat notice with no warning line (a session that never got a job) is listed too.
Exits 1 if any red warning was recorded, so a run with a warning can't pass quietly.
"""

import json
import sys
import urllib.error
import os
import urllib.request

# Every API call carries the machine key when it is set (ADFORGE_MACHINE_KEY, docs/azure.md):
# without it the app answers 401, as to anyone not signed in.
if os.environ.get("ADFORGE_MACHINE_KEY"):
    _opener = urllib.request.build_opener()
    _opener.addheaders.append(("Authorization", f"Bearer {os.environ['ADFORGE_MACHINE_KEY']}"))
    urllib.request.install_opener(_opener)

# The machine's API: this machine by default; ADFORGE_API (https://<SITE_ADDRESS>/api) for another.
API = os.environ.get("ADFORGE_API", "http://127.0.0.1:8000/api").rstrip("/")


def warnings(session_id: str) -> list[dict] | None:
    """The session's warnings, then any red chat notice none of them holds. An app from
    before the warnings API (404) is read from its chat notices alone, as before."""
    try:
        with urllib.request.urlopen(f"{API}/sessions/{session_id}/warnings/") as answer:
            found = json.load(answer)
    except urllib.error.HTTPError as error:
        if error.code != 404:
            raise
        found = []
    try:
        with urllib.request.urlopen(f"{API}/sessions/{session_id}/") as answer:
            messages = json.load(answer)["messages"]
    except urllib.error.HTTPError as error:
        if error.code != 404:
            raise
        return None
    texts = {w["text"] for w in found}
    found += [
        {"level": m["level"] or "info", "text": m["text"], "kind": "chat notice"}
        for m in messages
        if m.get("role") == "notice" and m["text"] and m["text"] not in texts
    ]
    return found


def main() -> int:
    sessions = json.load(open(sys.argv[1]))
    lines = ["# Warnings the app recorded", ""]
    red_ads = []
    visible_count = 0
    for number, session_id in sessions.items():
        found = warnings(session_id)
        if found is None:
            continue
        visible_count += 1
        red = [w for w in found if w.get("level") == "problem"]
        grey = [w for w in found if w.get("level") != "problem"]
        if red:
            red_ads.append(number)
        lines.append(f"## #{number}: {len(red)} red, {len(grey)} grey")
        lines += [f"- RED [{w.get('kind', '?')}]: {w['text']}" for w in red]
        lines += [f"- grey [{w.get('kind', '?')}]: {w['text']}" for w in grey]
        lines.append("")
    summary = (
        f"RED WARNINGS in {len(red_ads)} of {visible_count} ads: #{', #'.join(red_ads)}"
        if red_ads
        else f"No red warnings in {visible_count} ads."
    )
    lines.insert(2, f"**{summary}**\n")
    text = "\n".join(lines)
    print(text)
    if len(sys.argv) > 2:
        open(sys.argv[2], "w").write(text)
    return 1 if red_ads else 0


if __name__ == "__main__":
    sys.exit(main())
