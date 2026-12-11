"""python status.py <run-dir> [full]: last message of each ad, plus who spoke last."""
import json, os, sys, urllib.request
from urllib.error import HTTPError
# Every API call carries the machine key when it is set (ADFORGE_MACHINE_KEY, docs/azure.md):
# without it the app answers 401, as to anyone not signed in.
if os.environ.get("ADFORGE_MACHINE_KEY"):
    _opener = urllib.request.build_opener()
    _opener.addheaders.append(("Authorization", f"Bearer {os.environ['ADFORGE_MACHINE_KEY']}"))
    urllib.request.install_opener(_opener)

# The machine's API: this machine by default; ADFORGE_API (https://<SITE_ADDRESS>/api) for another.
B = os.environ.get("ADFORGE_API", "http://127.0.0.1:8000/api").rstrip("/"); RUN = sys.argv[1]
ads = json.load(open(os.path.join(RUN, "ads.json")))
n = 2000 if len(sys.argv) > 2 else 220
for name, sid in ads.items():
    try:
        ms = json.load(urllib.request.urlopen(f"{B}/sessions/{sid}/"))["messages"]
    except HTTPError as error:
        if error.code == 404:
            continue
        raise
    last = ms[-1]
    print(f"== {name} msgs={len(ms)} last={last['role']}/{last.get('level','')}: {last.get('text','')[:n]!r}")
