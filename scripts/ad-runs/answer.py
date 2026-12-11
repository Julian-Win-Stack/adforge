"""Answer as the shop owner: python answer.py <run-dir> <key> "<text>". Logs to <run-dir>/owner-answers-live.log."""
import json, os, sys, urllib.request, datetime
# Every API call carries the machine key when it is set (ADFORGE_MACHINE_KEY, docs/azure.md):
# without it the app answers 401, as to anyone not signed in.
if os.environ.get("ADFORGE_MACHINE_KEY"):
    _opener = urllib.request.build_opener()
    _opener.addheaders.append(("Authorization", f"Bearer {os.environ['ADFORGE_MACHINE_KEY']}"))
    urllib.request.install_opener(_opener)

# The machine's API: this machine by default; ADFORGE_API (https://<SITE_ADDRESS>/api) for another.
B = os.environ.get("ADFORGE_API", "http://127.0.0.1:8000/api").rstrip("/")
RUN = sys.argv[1]
ads = json.load(open(os.path.join(RUN, "ads.json")))
name, text = sys.argv[2], sys.argv[3]
sid = ads[name]
msgs = json.load(urllib.request.urlopen(f"{B}/sessions/{sid}/"))["messages"]
q = next((m.get("text", "") for m in reversed(msgs) if m.get("role") not in ("user", "notice")), "")
r = urllib.request.Request(f"{B}/sessions/{sid}/messages/", method="POST", data=json.dumps({"text": text}).encode(), headers={"Content-Type": "application/json"})
urllib.request.urlopen(r)
with open(os.path.join(RUN, "owner-answers-live.log"), "a") as f:
    f.write(f"## {name} {datetime.datetime.now(datetime.timezone.utc):%H:%M}Z\nQ: {q}\nA: {text}\n\n")
print("sent", name)
