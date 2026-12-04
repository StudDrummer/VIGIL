"""ISSUES_V1 (level 3 debugging): crashes, errors and reports are grouped by root cause, counted by
people, emailed only when new (or back after a fix), readable by the triage agent with its own key,
and gateway / camera-server errors become issues by themselves."""
import hashlib
import json
import os
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
TMP = tempfile.mkdtemp()


class Site(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        code = 500 if self.path.startswith("/broken") else 200
        self.send_response(code); self.send_header("Content-Type", "application/json"); self.end_headers()
        self.wfile.write(b"{}")


site = HTTPServer(("127.0.0.1", 5097), Site)
threading.Thread(target=site.serve_forever, daemon=True).start()

os.makedirs(os.path.join(TMP, "config"))
json.dump({"sites": [{"id": "home01", "name": "Bedroom", "api_key": "sitekey", "ntfy_topic": "",
                      "setup_code": "K7Q2-M9XD", "internal_url": "http://127.0.0.1:5097"}]},
          open(os.path.join(TMP, "config", "sites.json"), "w"))
os.environ.update(VIGIL_CONFIG=os.path.join(TMP, "config"), VIGIL_DATA=os.path.join(TMP, "data"), VIGIL_WATCHDOG="0")
sys.path.insert(0, os.path.join(HERE, "..", "cloud", "gateway"))
import gateway  # noqa: E402

@gateway.app.route("/_boom")
def _boom():
    return {}["x"]


gateway.app.config["PROPAGATE_EXCEPTIONS"] = False
MAILS = []
gateway.send_email = lambda to, subj, body, wait=False: MAILS.append((to, subj, body)) or True
C = gateway.app.test_client()
fails = 0


def check(name, ok, extra=""):
    global fails
    print(("PASS  " if ok else "FAIL  ") + name + ("" if ok else "   " + str(extra)))
    fails += 0 if ok else 1


def user(email, admin=0):
    c = gateway.sqlite3.connect(gateway.DB_PATH)
    cur = c.execute("INSERT INTO users (email, name, pw_hash, is_admin) VALUES (?,?,?,?)", (email, email, "x", admin))
    uid = cur.lastrowid
    tok = "tok-" + email
    c.execute("INSERT INTO tokens VALUES (?,?,?,?,?)", (gateway._h(tok), uid, time.time(), time.time() + 9e6, ""))
    c.execute("INSERT INTO grants VALUES (?,?,?)", (uid, "home01", "owner"))
    c.commit(); c.close()
    return tok


admin = user("admin@x.test", 1)
a = user("a@x.test")
b = user("b@x.test")

# 1. The same crash with different numbers and times is one issue, counted by people
crash1 = "2026-12-03T10:00:00.123Z FATAL Cannot read property 'id' of undefined | at renderPerson (address at index.bundle:1:23456)"
crash2 = "2026-12-04T11:22:33.999Z FATAL Cannot read property 'name' of undefined | at renderPerson (address at index.bundle:1:99999)"
r1 = C.post("/feedback", json={"kind": "crash", "errors": [crash1], "app_version": "1.0 (18)", "site_id": "home01",
                                "crumbs": ["tab today", "open person"]}, headers={"X-VIGIL-Key": a}).get_json()
n_after_first = len(MAILS)
r2 = C.post("/feedback", json={"kind": "crash", "errors": [crash2], "app_version": "1.0 (18)"}, headers={"X-VIGIL-Key": b}).get_json()
r3 = C.post("/feedback", json={"kind": "crash", "errors": [crash2], "app_version": "1.0 (18)"}, headers={"X-VIGIL-Key": b}).get_json()
check("same root cause -> same issue", r1["issue"] == r2["issue"] == r3["issue"], (r1, r2))
check("new crash emails the admin once", n_after_first == 1 and len(MAILS) == 1, MAILS)
check("subject says NEW", " NEW " in MAILS[0][1], MAILS[0][1])
other = C.post("/feedback", json={"kind": "crash", "errors": ["FATAL Network Error | at syncAll (x)"]}, headers={"X-VIGIL-Key": a}).get_json()
check("a different crash is a different issue", other["issue"] != r1["issue"])

# 2. The triage agent needs its key; admins may read too; families may not
check("no key -> refused", C.get("/triage/issues").status_code == 401)
check("family account -> refused", C.get("/triage/issues", headers={"X-VIGIL-Key": a}).status_code == 401)
c = gateway._issues_db()
c.execute("INSERT OR REPLACE INTO gw_settings VALUES ('triage_token_sha256', ?)", (hashlib.sha256(b"vt_secret").hexdigest(),))
c.commit(); c.close()
check("wrong triage key -> refused", C.get("/triage/issues", headers={"X-VIGIL-Triage": "vt_wrong"}).status_code == 401)
j = C.get("/triage/issues", headers={"X-VIGIL-Triage": "vt_secret"}).get_json()
top = j["issues"][0]
check("ranked by people: the 2-person crash first", top["fp"] == r1["issue"] and top["people"] == 2 and top["events"] == 3, top)
check("samples carry breadcrumbs and errors", any(s["crumbs"] == ["tab today", "open person"] for s in top["samples"]), top["samples"])
check("no emails in what the agent reads", "@x.test" not in json.dumps(j))
check("admin sign-in can read", C.get("/triage/issues", headers={"X-VIGIL-Key": admin}).status_code == 200)

# 3. "What were you doing?" goes onto the crash report
C.post("/feedback", json={"follow_up": r1["report_id"], "text": "I opened Grandpa's page"}, headers={"X-VIGIL-Key": a})
j = C.get("/triage/issues", headers={"X-VIGIL-Triage": "vt_secret"}).get_json()
texts = [s["text"] for i in j["issues"] for s in i["samples"]]
check("crash note attached", "I opened Grandpa's page" in texts, texts)

# 4. Marked fixed, then it happens again -> open again and emailed as CAME BACK
m = C.post("/triage/issues/" + r1["issue"], json={"status": "fixed", "fixed_in": "1.0 (19)"}, headers={"X-VIGIL-Triage": "vt_secret"})
check("mark fixed", m.status_code == 200)
before = len(MAILS)
C.post("/feedback", json={"kind": "crash", "errors": [crash1]}, headers={"X-VIGIL-Key": a})
st = [i for i in gateway.top_issues(days=7, limit=50, status=("open",)) if i["fp"] == r1["issue"]]
check("regression reopens the issue", len(st) == 1)
check("regression emailed as CAME BACK", len(MAILS) == before + 1 and "CAME BACK" in MAILS[-1][1], MAILS[-1:])

# 5. Errors (not crashes) are counted but never email
before = len(MAILS)
C.post("/feedback", json={"kind": "error", "errors": ["Unhandled promise: timeout of 10000ms exceeded"]}, headers={"X-VIGIL-Key": a})
check("errors do not email", len(MAILS) == before)

# 6. Reports a person wrote always email
C.post("/feedback", json={"text": "camera says offline"}, headers={"X-VIGIL-Key": a})
check("written report emails", "report" in MAILS[-1][1])

# 7. A camera server error through the proxy becomes an issue, ids folded together
C.get("/s/home01/broken/123", headers={"X-VIGIL-Key": a})
C.get("/s/home01/broken/456", headers={"X-VIGIL-Key": b})
site_issues = [i for i in gateway.top_issues(days=7, limit=50) if i["kind"] == "site"]
check("camera-server 500s grouped into one issue, at most one record a minute",
      len(site_issues) == 1 and site_issues[0]["events"] == 1, site_issues)


# 8. A gateway bug becomes an issue and the caller gets a calm message, quickly, even mid-write
r = C.get("/_boom")
t0 = time.time()
r2 = C.post("/auth/login", json={"email": "x@y.test", "password": 123})
check("a 500 in the middle of a write answers at once (no lock wait)", time.time() - t0 < 3, time.time() - t0)
# a crash note can only go onto one's own crash
C.post("/feedback", json={"follow_up": r1["report_id"], "text": "not mine"}, headers={"X-VIGIL-Key": b})
j = C.get("/triage/issues", headers={"X-VIGIL-Triage": "vt_secret"}).get_json()
check("cannot write onto someone else's crash", "not mine" not in json.dumps(j))
srv = [i for i in gateway.top_issues(days=7, limit=50) if i["kind"] == "server"]
check("gateway 500 recorded", r.status_code == 500 and len(srv) == 1 and "KeyError" in srv[0]["title"], (r.status_code, srv))

# 9. The daily digest lists open issues
gateway._DIGEST["day"] = None
t = time.mktime(time.strptime("2026-12-05 %02d:05" % gateway.DIGEST_HOUR_UTC, "%Y-%m-%d %H:%M")) - time.timezone
before = len(MAILS)
gateway.fleet_digest(now=t)
dig = MAILS[before:]
check("digest lists open issues", dig and "App and server problems still open" in dig[0][2] and r1["issue"] in dig[0][2],
      dig[0][2] if dig else "no digest")

print("%d failed" % fails)
sys.exit(1 if fails else 0)
