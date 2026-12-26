"""RESPONDER_V1: when one person taps "I am checking on them" on a fall, everyone else on that camera is told
who is on it, and later how it turned out. The person who tapped is not told about themselves, lab tests and
other alerts stay quiet, tapping twice says it once, and a slow or broken push never slows the tap."""
import json
import os
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
TMP = tempfile.mkdtemp()
ALERTS = [{"id": 1, "alert_type": "fall", "payload": {"message": "Fall detected by camera"}},
          {"id": 2, "alert_type": "bed_exit", "payload": {}},
          {"id": 3, "alert_type": "fall", "payload": {"message": "LAB TEST: x", "lab": True}},
          {"id": 4, "alert_type": "fall", "payload": "not json"}]


class Site(BaseHTTPRequestHandler):
    def _go(self, d, code=200):
        b = json.dumps(d).encode()
        self.send_response(code); self.send_header("Content-Length", str(len(b))); self.end_headers(); self.wfile.write(b)

    def do_GET(self):
        self._go(ALERTS if self.path.startswith("/alerts/all") else {})

    def do_POST(self):
        self.rfile.read(int(self.headers.get("Content-Length") or 0))
        self._go({"error": "alert not found"}, 404) if "/99/" in self.path else self._go({"status": "ok"})

    def log_message(self, *a):
        pass


srv = HTTPServer(("127.0.0.1", 0), Site)
threading.Thread(target=srv.serve_forever, daemon=True).start()
os.makedirs(os.path.join(TMP, "config"))
json.dump({"sites": [{"id": "home01", "name": "Living room", "home": "Lals Home", "api_key": "k1", "ntfy_topic": "",
                      "setup_code": "K7Q2-M9XD", "internal_url": "http://127.0.0.1:%d" % srv.server_port}]},
          open(os.path.join(TMP, "config", "sites.json"), "w"))
os.environ.update(VIGIL_CONFIG=os.path.join(TMP, "config"), VIGIL_DATA=os.path.join(TMP, "data"), VIGIL_WATCHDOG="0")
sys.path.insert(0, os.path.join(HERE, "..", "cloud", "gateway"))
import gateway  # noqa: E402

C = gateway.app.test_client()
SENT = []
HOLD = {"s": 0}


def fake_apns(ids, title, body, site_id=None, kind="alert", urgent=False):
    time.sleep(HOLD["s"])
    if HOLD["s"] < 0.5:
        SENT.append((sorted(ids), title, body, kind, urgent))
    return len(ids)


gateway.send_apns = fake_apns


def user(name, by=None):
    t = C.post("/auth/signup", json={"email": name.split()[0].lower() + "@x.com", "password": "good password", "name": name}).json["token"]
    code = C.post("/auth/site/home01/invites", headers=by).json["code"] if by else "K7Q2M9XD"
    C.post("/auth/claim", json={"code": code}, headers={"X-VIGIL-Key": t})
    return {"X-VIGIL-Key": t}


def wait(n):
    for _ in range(60):
        if len(SENT) >= n:
            break
        time.sleep(0.05)
    time.sleep(0.15)
    return len(SENT)


def test_responder():
    rushil = user("Rushil M")
    mom = user("Shivani M", by=rushil)
    wait(1)
    SENT.clear()                                     # "someone joined" told the owner; the rest is about the fall
    ids = gateway._site_user_ids("home01")
    r = C.post("/s/home01/alerts/1/ack", json={"acknowledged_by": "Rushil"}, headers=rushil)
    assert r.status_code == 200 and wait(1) == 1, SENT
    to, title, body, kind, urgent = SENT[0]
    assert len(to) == len(ids) - 1, "everyone but the person who tapped"
    assert title == "Someone is checking on them" and "Living room" in body and "Lals Home" in body
    C.post("/s/home01/alerts/1/ack", json={}, headers=rushil)                       # twice: said once
    assert wait(2) == 1
    C.post("/s/home01/alerts/1/ack", json={}, headers=mom)                          # a second person joins: the first is told
    assert wait(2) == 2 and SENT[1][1] == "Someone is checking on them"
    for path in ("alerts/2/ack", "alerts/3/ack", "alerts/99/ack", "alerts/1/outcome"):   # other alert, lab, unknown, "not sure"
        C.post("/s/home01/" + path, json={"outcome": "unsure"}, headers=rushil)
    assert wait(3) == 2, SENT[2:]
    C.post("/s/home01/alerts/1/outcome", json={"outcome": "false_alarm"}, headers=rushil)
    assert wait(3) == 3 and SENT[2][1] == "All clear" and SENT[2][4] is False
    C.post("/s/home01/alerts/4/outcome", json={"outcome": "real"}, headers=rushil)
    assert wait(4) == 4 and "real fall" in SENT[3][1].lower() and SENT[3][4] is True
    assert not any(n in t + b for _, t, b, _, _ in SENT for n in ("Rushil", "Shivani")), "the website promises: no names in a push"
    HOLD["s"] = 2
    t = time.time()
    ALERTS.append({"id": 5, "alert_type": "fall", "payload": {}})
    assert C.post("/s/home01/alerts/5/ack", json={}, headers=rushil).status_code == 200
    assert time.time() - t < 1, "the tap waits for nobody's phone"


if __name__ == "__main__":
    test_responder()
    print("ok")
