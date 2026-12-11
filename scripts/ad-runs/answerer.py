"""Answers one test chat as its shop owner, so the ad agent never waits on a person.

  python3 answerer.py <run-dir>

start_chat.py starts it as a systemd unit, so it outlives the Azure run command that started
it; don't start it by hand. It reads <run-dir>/chat.json (written by start_chat.py) and the
answer sheet <run-dir>/answers.json:

  {"card": {"ideas": [0, 1, 2]},       # body for an open plan card (or {"use_picks": true}, ...)
   "say": "Go with your own pick.",    # typed answer to a question no card covers
   "say_after": 30,                    # seconds the chat must wait on the owner first
   "most_says": 5}                     # typed answers at most, then a STOP line

Every POLL seconds, through the local API with ADFORGE_MACHINE_KEY:
- An open plan card is answered from the sheet. "ideas" outside the card's choices are left
  out; a card that takes none, or refuses the sheet's body, gets the agent's picks.
- When the app says the chat waits on its owner (X-Waiting-On-Owner) with no open card, the
  agent spoke last and nothing changed for say_after seconds, it sends the sheet's "say". When
  the chat waits for something typing can't give (the page-paste panel, a product photo) it
  writes a STOP line instead: a person must act.
- Runaway guards: at most MOST_CARDS cards and most_says typed answers, then a STOP line.
  The counts and the start time live in the run folder, so a restart keeps them.
- Every question and answer is appended to <run-dir>/owner-answers-live.log. Everything it
  does, every failed poll included, goes to <run-dir>/answerer.log and the unit's journal.
- It ends when every ad of the chat is finished, the chat is gone, or after max_hours.
"""
import datetime, json, os, subprocess, sys, time, urllib.error, urllib.request

B = "http://127.0.0.1:8000/api"
REPO = "/srv/adforge"
POLL = 10  # seconds between polls
FINISH_EVERY = 6  # polls between checks that every ad is finished
MOST_CARDS = 6  # a chat shown more plan cards than this is stuck
SHEET = {"card": {"ideas": [0, 1, 2]}, "say": "Go with your own pick.", "say_after": 30, "most_says": 5}
CARD_KEYS = {"use_picks", "ideas", "choices", "idea", "answers"}  # a plan card answer's body


def read_sheet(given):
    """The answer sheet: SHEET with `given` on top. A card body written at the top level
    ({"use_picks": true}) is taken as the card's. Unknown keys are refused."""
    given = dict(given)
    card = {k: given.pop(k) for k in list(given) if k in CARD_KEYS}
    if card:
        if "card" in given:
            raise ValueError("give the card's answer either under \"card\" or at the top, not both")
        given["card"] = card
    unknown = set(given) - set(SHEET)
    if unknown:
        raise ValueError(f"unknown answer sheet keys: {', '.join(sorted(unknown))}")
    return {**SHEET, **given}


def now():
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def req(method, path, data=None):
    """The answer's JSON body and its headers."""
    request = urllib.request.Request(
        B + path, method=method, data=json.dumps(data).encode() if data is not None else None,
        headers={"Content-Type": "application/json",
                 "Authorization": f"Bearer {os.environ.get('ADFORGE_MACHINE_KEY', '')}"})
    response = urllib.request.urlopen(request, timeout=60)
    text = response.read()
    return (json.loads(text) if text else {}), response.headers


def shell(code):
    out = subprocess.run(["docker", "compose", "-f", "deploy/compose.yml", "exec", "-T", "backend",
                          "python", "manage.py", "shell", "-c", code],
                         cwd=REPO, capture_output=True, text=True, timeout=180)
    if out.returncode:
        raise RuntimeError(out.stderr[-500:])
    return out.stdout


def card_body(card, sheet):
    """What the sheet answers `card` with."""
    want = sheet.get("card") or {"use_picks": True}
    if "ideas" not in want:
        return want
    plan = next((q for q in card.get("questions", []) if q.get("key") == "plan"), None)
    count = len(plan.get("choices", [])) if plan else 0
    ideas = [i for i in want["ideas"] if i < count]
    return {"ideas": ideas} if ideas else {"use_picks": True}


class Answerer:
    def __init__(self, run_dir, clock=time.time):
        self.run_dir, self.clock = run_dir, clock
        self.chat = json.load(open(os.path.join(run_dir, "chat.json")))
        self.sid = self.chat["session"]
        sheet_path = os.path.join(run_dir, "answers.json")
        self.sheet = read_sheet(json.load(open(sheet_path)) if os.path.exists(sheet_path) else {})
        self.state_path = os.path.join(run_dir, "answerer-state.json")
        state = json.load(open(self.state_path)) if os.path.exists(self.state_path) else {}
        self.cards, self.says = state.get("cards", 0), state.get("says", 0)
        self.answered = set()
        self.waiting_since = None  # (seq of the agent's last message, clock when first seen)
        self.said_stop = False
        self.stopped_at = None  # the agent message the last STOP line about typing was for
        self.polls = 0
        started = self.chat.get("started")
        self.began = (datetime.datetime.fromisoformat(started.replace("Z", "+00:00")).timestamp()
                      if started else clock())

    def save_state(self):
        temporary = self.state_path + ".tmp"
        with open(temporary, "w") as f:
            json.dump({"cards": self.cards, "says": self.says}, f)
        os.replace(temporary, self.state_path)

    def stop_once(self, seq, line):
        if self.stopped_at != seq:
            self.stopped_at = seq
            self.log(line)

    def log(self, line):
        line = f"{now()} {line}"
        print(line, flush=True)
        with open(os.path.join(self.run_dir, "answerer.log"), "a") as f:
            f.write(line + "\n")

    def owner_log(self, question, answer):
        with open(os.path.join(self.run_dir, "owner-answers-live.log"), "a") as f:
            f.write(f"## {self.chat.get('name', self.sid)} {now()}\nQ: {question}\nA: {answer}\n\n")

    def answer_card(self, card):
        if self.cards >= MOST_CARDS:
            if not self.said_stop:
                self.said_stop = True
                self.log(f"STOP: plan card shown {self.cards + 1} times; not answering more cards")
            return
        body = card_body(card, self.sheet)
        url = f"/sessions/{self.sid}/plan-cards/{card['id']}/answer/"
        try:
            req("POST", url, body)
        except urllib.error.HTTPError as e:
            if e.code != 400 or body == {"use_picks": True}:
                self.log(f"CARD ANSWER FAILED card {card['id']} {body}: HTTP {e.code} {e.read()[:300]!r}")
                return  # tried again next poll
            self.log(f"CARD {card['id']} refused {body} (HTTP 400); answering with the agent's picks")
            body = {"use_picks": True}
            try:
                req("POST", url, body)
            except Exception as again:
                self.log(f"CARD ANSWER FAILED card {card['id']} {body}: {again}")
                return
        except Exception as e:  # a timeout or reset, as during a deploy: tried again next poll
            self.log(f"CARD ANSWER FAILED card {card['id']} {body}: {e}")
            return
        self.answered.add(card["id"]); self.cards += 1; self.save_state()
        plan = next((q for q in card.get("questions", []) if q.get("key") == "plan"), None)
        titles = "; ".join(f"{n}. {c.get('title', '')}" for n, c in enumerate(plan["choices"], 1)) if plan else ""
        self.log(f"ANSWERED card {card['id']} with {body}")
        self.owner_log(f"[plan card {card['id']}] {titles}", json.dumps(body))

    def poll(self):
        """One look at the chat. False once the answerer should end."""
        self.polls += 1
        try:
            msgs, headers = req("GET", f"/sessions/{self.sid}/messages/")
        except urllib.error.HTTPError as e:
            if e.code == 404:
                self.log("STOP: the chat is gone (404); answerer ends")
                return False
            self.log(f"POLL FAILED: HTTP {e.code}")
            return True
        except Exception as e:
            self.log(f"POLL FAILED: {e}")
            return True
        self.answered |= {m.get("answers_plan_card") for m in msgs if m.get("answers_plan_card")}
        open_cards = [m["plan_card"] for m in msgs
                      if m.get("plan_card") and m["plan_card"].get("state") == "open"
                      and m["plan_card"]["id"] not in self.answered]
        for card in open_cards:
            self.answer_card(card)
        if open_cards:
            self.waiting_since = None
        else:
            self.answer_typed(msgs, headers)
        if self.polls % FINISH_EVERY == 0 and headers.get("X-Producer-Working") != "true":
            if self.all_finished():
                self.log("DONE: every ad of the chat is finished; answerer ends")
                return False
        hours = (self.clock() - self.began) / 3600
        if hours >= float(self.chat.get("max_hours", 6)):
            self.log(f"STOP: answerer ran {hours:.1f} hours; answerer ends")
            return False
        return True

    def answer_typed(self, msgs, headers):
        waits = headers.get("X-Waiting-On-Owner") == "true" and headers.get("X-Session-Paused") != "true"
        talk = [m for m in msgs if m.get("role") in ("user", "agent")]
        if not waits or not talk or talk[-1]["role"] == "user":
            self.waiting_since = None
            return
        last = talk[-1]
        if self.waiting_since is None or self.waiting_since[0] != last["seq"]:
            self.waiting_since = (last["seq"], self.clock())
            self.log(f"WAITING on the owner after: {last.get('text', '')[:200]!r}")
            return
        if self.clock() - self.waiting_since[1] < float(self.sheet["say_after"]):
            return
        if self.stopped_at == last["seq"]:
            return  # a STOP line was written for this question: a person must act
        if self.says >= int(self.sheet["most_says"]):
            self.stop_once(last["seq"], f"STOP: sent {self.says} typed answers and the chat still "
                                        "waits; not sending more. A person must answer.")
            return
        ask = self.ask_typing_cannot_answer()
        if ask:
            self.stop_once(last["seq"], f"STOP: the chat waits for {ask}; typing can't give it. "
                                        "A person must act.")
            return
        try:
            req("POST", f"/sessions/{self.sid}/messages/", {"text": self.sheet["say"]})
        except Exception as e:
            self.log(f"TYPED ANSWER FAILED: {e}")
            return
        self.says += 1; self.save_state()
        self.waiting_since = None
        self.log(f"SAID {self.sheet['say']!r} to: {last.get('text', '')[:200]!r}")
        self.owner_log(last.get("text", ""), self.sheet["say"])

    def ask_typing_cannot_answer(self):
        """What the chat asks that a typed answer can't give (chat/owner_waiting.py), or None."""
        code = ("from chat import owner_waiting\nfrom chat.models import Session\n"
                f"r = owner_waiting._with_asks(Session.objects.filter(pk='{self.sid}'))"
                ".values('panel_wanted', 'no_product_photo').first() or {}\n"
                "print('ASKS', int(bool(r.get('panel_wanted'))), int(bool(r.get('no_product_photo'))))")
        try:
            panel, photo = next(l for l in shell(code).splitlines() if l.startswith("ASKS ")).split()[1:]
        except Exception as e:
            self.log(f"ASKS CHECK FAILED: {e}; typing anyway")
            return None
        if panel == "1":
            return "the product page pasted into its panel"
        if photo == "1":
            return "a product photo"
        return None

    def all_finished(self):
        code = ("from jobs.models import Job, ProducedItem as P\n"
                f"jobs = Job.objects.filter(session_id='{self.sid}', dropped_at=None)\n"
                "left = jobs.exclude(produced__kind=P.Kind.FINISHED_AD).count()\n"
                "print('ADS', jobs.count(), left)")
        try:
            out = shell(code)
            total, left = next(l for l in out.splitlines() if l.startswith("ADS ")).split()[1:]
        except Exception as e:
            self.log(f"FINISH CHECK FAILED: {e}")
            return False
        return int(total) > 0 and int(left) == 0


def main(run_dir):
    answerer = Answerer(run_dir)
    answerer.log(f"STARTED answering chat {answerer.sid} with sheet {json.dumps(answerer.sheet)}")
    while answerer.poll():
        time.sleep(POLL)


if __name__ == "__main__":
    main(sys.argv[1])
