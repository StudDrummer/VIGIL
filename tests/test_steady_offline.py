"""STEADY_OFFLINE_V1: one slow or failed check of a camera's server (a network blip, a restart after an
update) never sends an offline + back-online pair; a camera that really stops is still announced within
about 4 minutes; every change is written down with why."""
import json
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
TMP = tempfile.mkdtemp()
os.makedirs(os.path.join(TMP, "config"))
json.dump({"sites": [{"id": "home00", "name": "Jetson", "api_key": "k", "internal_url": "http://127.0.0.1:1"}]},
          open(os.path.join(TMP, "config", "sites.json"), "w"))
os.environ.update(VIGIL_CONFIG=os.path.join(TMP, "config"), VIGIL_DATA=os.path.join(TMP, "data"), VIGIL_WATCHDOG="0")
sys.path.insert(0, os.path.join(HERE, "..", "cloud", "gateway"))
import gateway  # noqa: E402

SENT = []
gateway._alert_site = lambda s, title, msg, priority="high": SENT.append(title)
gateway._email_site = lambda s, subj, body: None
ANSWER = {}
gateway._check_site = lambda s: (ANSWER.get("d", {}), ANSWER.get("age"))
fails = 0


def check(name, ok, extra=""):
    global fails
    print(("PASS  " if ok else "FAIL  ") + name + ("" if ok else "   " + str(extra)))
    fails += 0 if ok else 1


t = 1_000_000.0


def tick(d, age, step=60):
    global t
    t += step
    ANSWER.update(d=d, age=age)
    gateway.watchdog_tick(now=t)


ok = ({"online": True}, 5)
unreach = ({}, None)
tick(*ok)
check("starts online", gateway._STATUS["home00"]["online"] is True)
# server unreachable for 2 minutes (Tailscale blip / update restart), heartbeats resume
tick(*unreach); tick(*unreach); tick(*ok)
check("a 2-minute blip sends nothing", SENT == [], SENT)
# one stale answer alone sends nothing
tick({"online": True}, 200); tick(*ok)
check("a single stale check sends nothing", SENT == [], SENT)
# really stopped: heartbeats stale for good
for _ in range(6):
    tick({"online": True}, 400)
check("a real stop is announced once", SENT == ["VIGIL: monitoring offline"], SENT)
tick(*ok)
check("and back online once", SENT == ["VIGIL: monitoring offline", "VIGIL: monitoring restored"], SENT)
# unreachable for long: counted from the last real heartbeat, announced
SENT.clear()
for _ in range(5):
    tick(*unreach)
check("unreachable for 5 minutes is announced", SENT == ["VIGIL: monitoring offline"], SENT)
log = [json.loads(l) for l in open(os.path.join(TMP, "data", "camera_transitions.jsonl"))]
check("changes are written down with why", [r["what"] for r in log] == ["offline", "back online", "offline"]
      and log[-1]["camera_server_reachable"] is False, log)
print("%d failed" % fails)
sys.exit(1 if fails else 0)
