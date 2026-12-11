"""Starts one test chat with its auto-answerer, in one step. The only way to start a test chat.

  python3 start_chat.py <run-dir> --name "Tiny redraw 2" --owner julian@example.com \
      (--message "https://shop.test/product" | --message-file first.txt) \
      [--answers sheet.json] [--max-hours 6]

Run on the box (it calls http://127.0.0.1:8000/api and the backend container), as root, with
ADFORGE_MACHINE_KEY exported from deploy/.env (docs/azure.md). In order, it:
1. refuses (exit 1, nothing made) when the API is down, the key is unset, systemd-run is
   missing, <run-dir> already holds a chat, or the owner isn't found;
2. makes the chat, puts it under --owner (account id, email or username; default the
   "machine" account) and names it --name;
3. writes <run-dir>/chat.json and <run-dir>/answers.json (the answer sheet: --answers, else
   answerer.SHEET: all 3 ideas on the plan card, "Go with your own pick." after 30 s);
4. starts answerer.py for the chat as the systemd unit adforge-answer-<first 8 of the id>,
   so it outlives the run command, and checks it is running. If it isn't, it stops here:
   the first message is never sent without an answerer;
5. sends the first message.
Watch: <run-dir>/answerer.log (or journalctl -u <unit>); questions and answers in
<run-dir>/owner-answers-live.log. Stop early: systemctl stop <unit>.
"""
import argparse, json, os, shutil, subprocess, sys, time, urllib.error, urllib.request

B = "http://127.0.0.1:8000/api"
REPO = "/srv/adforge"
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from answerer import SHEET  # noqa: E402


def req(method, path, data=None):
    request = urllib.request.Request(
        B + path, method=method, data=json.dumps(data).encode() if data is not None else None,
        headers={"Content-Type": "application/json",
                 "Authorization": f"Bearer {os.environ.get('ADFORGE_MACHINE_KEY', '')}"})
    text = urllib.request.urlopen(request, timeout=60).read()
    return json.loads(text) if text else {}


def shell(code):
    out = subprocess.run(["docker", "compose", "-f", "deploy/compose.yml", "exec", "-T", "backend",
                          "python", "manage.py", "shell", "-c", code],
                         cwd=REPO, capture_output=True, text=True, timeout=180)
    if out.returncode:
        raise RuntimeError(out.stderr[-500:])
    return out.stdout


def refuse(why):
    print(f"Cannot start: {why}", flush=True)
    raise SystemExit(1)


def owner_id(owner):
    code = ("from django.contrib.auth.models import User\nfrom django.db.models import Q\n"
            f"o = {owner!r}\n"
            "u = User.objects.filter(pk=int(o)).first() if o.isdigit() else "
            "User.objects.filter(Q(email__iexact=o) | Q(username__iexact=o)).first()\n"
            "print('OWNER', u.pk if u else 'NONE')")
    found = next(l for l in shell(code).splitlines() if l.startswith("OWNER ")).split()[1]
    return None if found == "NONE" else int(found)


def main(argv):
    ap = argparse.ArgumentParser()
    ap.add_argument("run_dir"); ap.add_argument("--name", required=True)
    ap.add_argument("--owner", help="account id, email or username; default the machine account")
    first = ap.add_mutually_exclusive_group(required=True)
    first.add_argument("--message"); first.add_argument("--message-file")
    ap.add_argument("--answers", help="answer sheet JSON (see answerer.py)")
    ap.add_argument("--max-hours", type=float, default=6.0)
    a = ap.parse_args(argv)
    run_dir = os.path.abspath(a.run_dir)
    text = a.message if a.message is not None else open(a.message_file).read()
    if not text.strip():
        refuse("the first message is empty")
    sheet = {**SHEET, **(json.load(open(a.answers)) if a.answers else {})}

    if not os.environ.get("ADFORGE_MACHINE_KEY"):
        refuse("export ADFORGE_MACHINE_KEY from deploy/.env (docs/azure.md)")
    if not shutil.which("systemd-run"):
        refuse("systemd-run is missing, so the answerer can't outlive this command")
    if os.path.exists(os.path.join(run_dir, "chat.json")):
        refuse(f"{run_dir} already holds a chat; use a new run folder")
    try:
        req("GET", "/sessions/")
    except Exception as e:
        refuse(f"the app's API at {B} is not answering: {e}")
    owner = None
    if a.owner:
        try:
            owner = owner_id(a.owner)
        except Exception as e:
            refuse(f"the backend container can't be asked: {e}")
        if owner is None:
            refuse(f"no account {a.owner!r}")

    sid = req("POST", "/sessions/", {})["id"]
    put = f"owner_id={owner}, " if owner is not None else ""
    shell("from chat.models import Session\n"
          f"Session.objects.filter(pk='{sid}').update({put}name={a.name!r})")
    unit = f"adforge-answer-{sid[:8]}"
    os.makedirs(run_dir, exist_ok=True)
    chat = {"session": sid, "owner": owner, "name": a.name, "unit": unit, "max_hours": a.max_hours,
            "started": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
    json.dump(chat, open(os.path.join(run_dir, "chat.json"), "w"), indent=1)
    json.dump(sheet, open(os.path.join(run_dir, "answers.json"), "w"), indent=1)

    started = subprocess.run(["systemd-run", f"--unit={unit}", "--collect",
                              "--setenv=ADFORGE_MACHINE_KEY", "--property=Restart=on-failure",
                              sys.executable, os.path.join(HERE, "answerer.py"), run_dir],
                             capture_output=True, text=True)
    time.sleep(2)
    active = subprocess.run(["systemctl", "is-active", unit], capture_output=True, text=True)
    if started.returncode or active.stdout.strip() != "active":
        refuse(f"the answerer did not start ({started.stderr.strip()[-300:]} "
               f"{active.stdout.strip()}); chat {sid} was made but no message was sent")

    try:
        req("POST", f"/sessions/{sid}/messages/", {"text": text})
    except Exception as e:
        subprocess.run(["systemctl", "stop", unit], capture_output=True, text=True)
        refuse(f"the first message was refused ({e}); answerer {unit} stopped")
    print(f"STARTED chat {sid} '{a.name}' owner {owner or 'machine'}; answerer {unit}; "
          f"log {run_dir}/answerer.log", flush=True)


if __name__ == "__main__":
    main(sys.argv[1:])
