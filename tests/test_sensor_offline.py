"""SENSOR_OFFLINE_V1: a bathroom sensor that stops working is as serious as a camera that stops: the family is
told once, told when it is back, the app can show it, and an owner can forget a sensor that was taken down."""
import json
import os
import sqlite3
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
TMP = tempfile.mkdtemp()
os.makedirs(os.path.join(TMP, "config"))
with open(os.path.join(TMP, "config", "sites.json"), "w") as f:
    json.dump({"sites": [{"id": "home02", "name": "Hall", "api_key": "test-key", "internal_url": "http://127.0.0.1:1"}]}, f)
os.environ.update(VIGIL_CONFIG=os.path.join(TMP, "config"), VIGIL_DATA=os.path.join(TMP, "data"), VIGIL_WATCHDOG="0",
                  HOME=TMP, VIGIL_API_KEY="test-key")
os.makedirs(os.path.join(TMP, "passive-health-moniter"))
sys.path[:0] = [os.path.join(HERE, "..", "cloud", "gateway"), os.path.join(HERE, "..", "jetson-backend")]
import Server  # noqa: E402
import gateway  # noqa: E402

Server.init_db()
C, H = Server.app.test_client(), {"X-VIGIL-Key": "test-key"}


def event(e, room="Bathroom", sid="radar-bath"):
    return C.post("/sensor/event", json={"sensor_id": sid, "event": e, "room": room}, headers=H).get_json()


def age(minutes, sid="radar-bath"):
    c = Server.get_db()
    c.execute("UPDATE sensors SET last_seen=datetime('now','localtime',?) WHERE sensor_id=?", ("-%d minutes" % minutes, sid))
    c.commit(); c.close()


# the real camera server answers the gateway, without a network between them
class R:
    def __init__(self, r): self.r, self.ok, self.status_code = r, r.status_code < 400, r.status_code
    def json(self): return self.r.get_json()


DOWN = {"on": False}


def fake_get(url, headers=None, timeout=None, **k):
    if DOWN["on"]:
        raise gateway.requests.RequestException("down")
    return R(C.get(url.replace("http://127.0.0.1:1", ""), headers=headers))


gateway.requests.get = fake_get
gateway._check_site = lambda s: (({}, None) if DOWN["on"] else ({"online": True}, 5))
SENT = []
gateway._alert_site = lambda s, title, msg, priority="high": SENT.append((title, msg, priority))
gateway._email_site = lambda s, subj, body: None
T = [1_000_000.0]


def tick(n=1):
    for _ in range(n):
        T[0] += 60
        gateway.watchdog_tick(now=T[0])


def main():
    tick(3)
    assert SENT == [], "a home without sensors hears nothing"
    event("heartbeat")
    tick(3)
    assert SENT == [] and gateway._SENSORS["home02"][0]["online"] is True, gateway._SENSORS
    age(12); tick(3)
    assert SENT == [], "two missed heartbeats are not yet a problem"
    age(20); tick(1)
    assert SENT == [], "one check alone never announces"
    tick(5)
    assert len(SENT) == 1, SENT
    title, msg, pr = SENT[0]
    assert title == "VIGIL: bathroom sensor offline" and pr == "urgent" and "Falls there will not be detected" in msg, SENT
    assert gateway._SENSORS["home02"][0]["online"] is False
    # the camera's server itself is unreachable: that says nothing about the sensor
    DOWN["on"] = True; tick(1); DOWN["on"] = False
    event("heartbeat"); tick(1)
    assert [x[0] for x in SENT[1:]] == ["VIGIL: bathroom sensor working again"], SENT
    # VIGIL Cloud restarted while a sensor was dead for days: known already, shown but not announced again
    SENT.clear(); gateway._SENSORS.clear(); age(3000); tick(4)
    assert SENT == [] and gateway._SENSORS["home02"][0]["online"] is False, SENT
    # it died just before the restart: that is news
    gateway._SENSORS.clear(); age(30); tick(4)
    assert len(SENT) == 1, SENT
    # what the app gets
    with gateway.app.test_request_context():
        pub = json.dumps(gateway.public_site(gateway.sites()["home02"]), default=str)
    assert '"sensors"' in pub and '"Bathroom"' in pub, pub
    # taken down: forgotten, and nobody is told about it any more
    SENT.clear()
    assert C.delete("/sensors/radar-bath").status_code in (401, 403)
    assert C.delete("/sensors/radar-bath", headers=H).status_code == 200
    assert C.delete("/sensors/radar-bath", headers=H).status_code == 404
    tick(4)
    assert SENT == [] and gateway._SENSORS["home02"] == [], SENT
    # two sensors, two rooms: each speaks for itself
    event("heartbeat"); event("heartbeat", "Guest bath", "radar-guest"); tick(2)
    age(20, "radar-guest"); tick(3)
    assert [x[0] for x in SENT] == ["VIGIL: guest bath sensor offline"], SENT
    print("ok")


if __name__ == "__main__":
    main()
