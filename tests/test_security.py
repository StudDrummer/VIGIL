"""SECURITY_V1: the fixes from the security review stay fixed.
- "./" or "%2e" in a camera path cannot get around the privacy lock or the view log
- a family account cannot call the camera pipeline's own routes (fake a fall, fake "online")
- the user's own sign-in token is never forwarded to a camera server
- one account cannot guess a password from many addresses
- the box's setup page answers only phones on its setup Wi-Fi, and a camera password cannot add a setting"""
import json
import os
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
TMP = tempfile.mkdtemp()
SEEN = []


class Site(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _ok(self):
        SEEN.append((self.command, self.path, dict(self.headers)))
        self.send_response(200); self.send_header("Content-Type", "application/json"); self.end_headers()
        self.wfile.write(b"{}")

    do_GET = do_POST = _ok


site = HTTPServer(("127.0.0.1", 5096), Site)
threading.Thread(target=site.serve_forever, daemon=True).start()
os.makedirs(os.path.join(TMP, "config"))
json.dump({"sites": [{"id": "home01", "name": "Bedroom", "api_key": "sitekey", "internal_url": "http://127.0.0.1:5096"}]},
          open(os.path.join(TMP, "config", "sites.json"), "w"))
os.environ.update(VIGIL_CONFIG=os.path.join(TMP, "config"), VIGIL_DATA=os.path.join(TMP, "data"), VIGIL_WATCHDOG="0")
sys.path.insert(0, os.path.join(HERE, "..", "cloud", "gateway"))
sys.path.insert(0, os.path.join(HERE, "..", "relay"))
import gateway  # noqa: E402

C = gateway.app.test_client()
fails = 0


def check(name, ok, extra=""):
    global fails
    print(("PASS  " if ok else "FAIL  ") + name + ("" if ok else "   " + str(extra)))
    fails += 0 if ok else 1


c = gateway.sqlite3.connect(gateway.DB_PATH)
uid = c.execute("INSERT INTO users (email, name, pw_hash) VALUES (?,?,?)",
                ("fam@x.test", "F", gateway.generate_password_hash("right-password"))).lastrowid
c.execute("INSERT INTO tokens VALUES (?,?,?,?,?)", (gateway._h("famtok"), uid, time.time(), time.time() + 9e6, ""))
c.execute("INSERT INTO grants VALUES (?,?,?)", (uid, "home01", "caregiver"))
c.commit(); c.close()
H = {"X-VIGIL-Key": "famtok", "Authorization": "Bearer famtok"}
with gateway.app.app_context():
    gateway._set_pref("home01", "video_locked", "1")

# privacy lock cannot be dodged with dot segments
for p in ("/s/home01/camera/snapshot", "/s/home01/./camera/snapshot", "/s/home01/%2e/camera/snapshot",
          "/s/home01/x/../camera/snapshot"):
    SEEN.clear()
    C.get(p + "?view=video", headers=H)
    got = SEEN[-1][1] if SEEN else ""
    check("privacy lock holds for %s" % p, got.startswith("/camera/snapshot") and "view=skeleton" in got, got)

# pipeline-only routes refused for a family account
for p in ("alert/fall", "camera/heartbeat", "sensor/event", "debug/state"):
    SEEN.clear()
    r = C.post("/s/home01/" + p, json={}, headers=H)
    check("family cannot call %s" % p, r.status_code == 403 and not SEEN, r.status_code)
r = C.post("/s/home01/alerts/clear", json={}, headers=H)
check("normal app routes still pass", r.status_code == 200)

# the family's own token is not forwarded
SEEN.clear()
C.get("/s/home01/persons", headers=H)
hdrs = {k.lower(): v for k, v in SEEN[-1][2].items()}
check("camera server gets the site key, not the user's token",
      hdrs.get("x-vigil-key") == "sitekey" and "authorization" not in hdrs, hdrs)

# one account, many addresses: locked after 30 tries an hour
for i in range(31):
    C.post("/auth/login", json={"email": "fam@x.test", "password": "wrong%d" % i},
           headers={"X-Forwarded-For": "203.0.113.%d" % i})
r = C.post("/auth/login", json={"email": "fam@x.test", "password": "right-password"}, headers={"X-Forwarded-For": "198.51.100.9"})
check("account locked after many tries from many addresses", r.status_code == 429, r.status_code)
r = C.post("/auth/login", json={"email": "nobody@x.test", "password": "x"}, headers={"X-Forwarded-For": "198.51.100.10"})
check("unknown email: same answer as a wrong password", r.status_code == 401 and "wrong email or password" in r.get_data(True))

# the box's setup page
import wifi_setup as ws  # noqa: E402


class FakeReq(ws.H):
    def __init__(self, ip, body=b"", path="/api/setup"):
        import io
        self.client_address = (ip, 1234)
        self.path = path
        self.headers = {"Content-Length": str(len(body))}
        self.rfile = io.BytesIO(body)
        self.wfile = io.BytesIO()
        self.request_version = "HTTP/1.1"
        self.requestline = "POST %s HTTP/1.1" % path
        self.command = "POST"

    def log_message(self, *a):
        pass


ws.try_join = lambda *a, **k: None
ws._code = lambda cfg=None: "ABCD1234"
r = FakeReq("192.168.1.50", b"ssid=preconfigured", "/")
r.do_POST()
check("setup page refuses a device on the home network", b" 403 " in r.wfile.getvalue()[:40], r.wfile.getvalue()[:60])
saved = []
ws.save_camera_account = lambda u, p, path=None: saved.append((u, p))
body = json.dumps({"code": "ABCD1234", "tapo_user": "vigilcam", "tapo_pass": "x\nVIGIL_CLOUD_HOST=evil.example", "ssid": "Home"}).encode()
r = FakeReq("10.42.0.7", body)
r.do_POST()
check("a camera password with a line break is refused", b" 400 " in r.wfile.getvalue()[:40] and not saved, r.wfile.getvalue()[:80])

print("%d failed" % fails)
sys.exit(1 if fails else 0)
