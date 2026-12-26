"""ACCOUNTS_V1 / ALERT_EMAIL_V1, end to end against a real SMTP sink and a
fake camera site: sign up, add a camera by setup code, profile, password
reset by emailed code, and an alert email for a new fall."""
import json
import os
import re
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer

from aiosmtpd.controller import Controller

HERE = os.path.dirname(os.path.abspath(__file__))
TMP = tempfile.mkdtemp()
MAIL = []


class Sink:
    async def handle_DATA(self, server, session, envelope):
        MAIL.append((envelope.rcpt_tos[0], envelope.content.decode("utf-8", "replace")))
        return "250 OK"


smtp = Controller(Sink(), hostname="127.0.0.1", port=8025)
smtp.start()

ALERTS = [{"id": 1, "alert_type": "fall", "detected_at": "2026-11-03T10:00:00", "payload": {}}]


class Site(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        if self.headers.get("X-VIGIL-Key") != "sitekey":
            self.send_response(401); self.end_headers(); return
        body = json.dumps(ALERTS if self.path.startswith("/alerts/all") else {"online": True, "last_seen_minutes_ago": 0.1})
        self.send_response(200); self.send_header("Content-Type", "application/json"); self.end_headers()
        self.wfile.write(body.encode())


site = HTTPServer(("127.0.0.1", 5099), Site)
threading.Thread(target=site.serve_forever, daemon=True).start()

os.makedirs(os.path.join(TMP, "config"))
json.dump({"sites": [{"id": "home01", "name": "Nani - bedroom", "api_key": "sitekey", "ntfy_topic": "",
                      "setup_code": "K7Q2-M9XD", "internal_url": "http://127.0.0.1:5099",
                      "relay_key_sha256": __import__("hashlib").sha256(b"streampass").hexdigest()}]},
          open(os.path.join(TMP, "config", "sites.json"), "w"))
os.environ.update(VIGIL_CONFIG=os.path.join(TMP, "config"), VIGIL_DATA=os.path.join(TMP, "data"),
                  VIGIL_WATCHDOG="0", VIGIL_SMTP_HOST="127.0.0.1", VIGIL_SMTP_PORT="8025",
                  VIGIL_SMTP_FROM="VIGIL <alerts@vigilhealth.me>")
sys.path.insert(0, os.path.join(HERE, "..", "cloud", "gateway"))
import gateway  # noqa: E402
gw = gateway

C = gateway.app.test_client()


def wait_mail(n, t=10):
    end = time.time() + t
    while len(MAIL) < n and time.time() < end:
        time.sleep(0.1)
    return len(MAIL) >= n


def test_everything():
    r = C.post("/auth/signup", json={"email": "Dad@Example.com", "password": "short", "name": "Dad"})
    assert r.status_code == 400
    r = C.post("/auth/signup", json={"email": "Dad@Example.com", "password": "good password", "name": "Dad",
                                     "phone": "+91 98000 00000"})
    assert r.status_code == 200, r.json
    tok = r.json["token"]
    H = {"X-VIGIL-Key": tok}
    assert wait_mail(1) and "Welcome to VIGIL" in MAIL[-1][1]
    # VERIFY_EMAIL_V1: the welcome email carries a 6-digit code that confirms the address
    assert C.get("/auth/me", headers=H).json["user"]["email_verified"] is False
    vcode = re.search(r"address is (\d{6})", MAIL[-1][1]).group(1)
    assert C.post("/auth/verify", json={"code": "000000"}, headers=H).status_code == 400
    r = C.post("/auth/verify", json={"code": vcode}, headers=H)
    assert r.status_code == 200 and r.json["user"]["email_verified"] is True, r.json
    assert C.post("/auth/signup", json={"email": "dad@example.com", "password": "another one", "name": "x"}).status_code == 409
    # no camera yet; wrong code; right code (spaces, lower case, no dash all fine)
    assert C.get("/s/home01/camera/status", headers=H).status_code == 403
    assert C.post("/auth/claim", json={"code": "AAAA-BBBB"}, headers=H).status_code == 404
    r = C.post("/auth/claim", json={"code": "k7q2 m9xd"}, headers=H)
    assert r.status_code == 200 and r.json["sites"][0]["id"] == "home01", r.json
    assert r.json["role"] == "owner", r.json
    assert C.get("/s/home01/camera/status", headers=H).json["online"] is True
    # SINGLE_USE_CODE_V1: the card's code is used up; a second family member joins with an invite, as a caregiver
    r2 = C.post("/auth/signup", json={"email": "mom@example.com", "password": "good password", "name": "Mom"})
    assert C.post("/auth/claim", json={"code": "K7Q2M9XD"}, headers={"X-VIGIL-Key": r2.json["token"]}).status_code == 409
    invite = C.post("/auth/site/home01/invites", headers=H).json["code"]
    r3 = C.post("/auth/claim", json={"code": invite}, headers={"X-VIGIL-Key": r2.json["token"]})
    assert r3.status_code == 200 and r3.json["role"] == "caregiver", r3.json
    roles = dict(gateway.sqlite3.connect(gateway.DB_PATH).execute(
        "SELECT u.email, g.role FROM grants g JOIN users u ON u.id=g.user_id").fetchall())
    assert roles == {"dad@example.com": "owner", "mom@example.com": "caregiver"}, roles
    # profile saved and returned on every sign-in
    C.post("/auth/profile", json={"name": "Papa", "email_alerts": True}, headers=H)
    r = C.post("/auth/login", json={"email": "dad@example.com", "password": "good password"})
    assert r.json["user"]["name"] == "Papa" and r.json["user"]["phone"] == "+91 98000 00000" and r.json["sites"]
    # forgot password: code by email, wrong code refused, right code works
    n = len(MAIL)
    assert C.post("/auth/forgot", json={"email": "dad@example.com"}).json["status"] == "ok"
    assert C.post("/auth/forgot", json={"email": "nobody@example.com"}).json["status"] == "ok"
    assert wait_mail(n + 1)
    code = re.search(r"code is (\d{6})", MAIL[-1][1]).group(1)
    assert C.post("/auth/reset", json={"email": "dad@example.com", "code": "000000",
                                       "new_password": "new password 1"}).status_code == 400
    r = C.post("/auth/reset", json={"email": "dad@example.com", "code": code, "new_password": "new password 1"})
    assert r.status_code == 200 and r.json["token"]
    assert C.post("/auth/login", json={"email": "dad@example.com", "password": "good password"}).status_code == 401
    assert C.post("/auth/login", json={"email": "dad@example.com", "password": "new password 1"}).status_code == 200
    assert C.get("/auth/me", headers=H).status_code == 401          # old sessions ended by the reset
    # alerts: first pass only records where we are. Mom has not confirmed her email
    # yet, so the first fall goes to Dad only; once she confirms she gets them too.
    gateway._alert_email_once()
    n = len(MAIL)
    ALERTS.insert(0, {"id": 2, "alert_type": "fall", "detected_at": "2026-11-03T10:05:00", "payload": {"message": "x"}})
    gateway._alert_email_once()
    assert wait_mail(n + 1)
    time.sleep(1)
    assert [to for to, _ in MAIL[n:]] == ["dad@example.com"], MAIL[n:]
    tok3 = C.post("/auth/login", json={"email": "mom@example.com", "password": "good password"}).json["token"]
    H3 = {"X-VIGIL-Key": tok3}
    n = len(MAIL)
    assert C.post("/auth/verify/resend", headers=H3).status_code == 200 and wait_mail(n + 1)
    mcode = re.search(r"address is (\d{6})", MAIL[-1][1]).group(1)
    assert MAIL[-1][0] == "mom@example.com"
    assert C.post("/auth/verify", json={"code": mcode}, headers=H3).json["user"]["email_verified"] is True
    n = len(MAIL)
    ALERTS.insert(0, {"id": 4, "alert_type": "fall", "detected_at": "2026-11-03T10:30:00", "payload": {"message": "x"}})
    gateway._alert_email_once()
    assert wait_mail(n + 2)
    got = {to: body for to, body in MAIL[n:]}
    assert set(got) == {"dad@example.com", "mom@example.com"}
    assert "Possible fall" in got["dad@example.com"] and "Nani - bedroom" in got["dad@example.com"]
    # turning email alerts off stops them for that person only
    C.post("/auth/profile", json={"email_alerts": False}, headers=H3)
    n = len(MAIL)
    ALERTS.insert(0, {"id": 5, "alert_type": "stillness", "detected_at": "2026-11-03T11:00:00", "payload": {}})
    gateway._alert_email_once()
    assert wait_mail(n + 1)
    time.sleep(1)
    assert [to for to, _ in MAIL[n:]] == ["dad@example.com"]


def test_members_and_account_deletion():
    """MEMBERS_V1 / ACCOUNT_DELETE_V1: the owner sees who joined and can remove
    them; anyone can delete their account in the app (App Store 5.1.1(v))."""
    joined = [b for to, b in MAIL if to == "dad@example.com" and "joined" in b]
    assert joined and "mom@example.com" in joined[0], "owner was not told mom joined"
    tok_d = C.post("/auth/login", json={"email": "dad@example.com", "password": "new password 1"}).json["token"]
    tok_m = C.post("/auth/login", json={"email": "mom@example.com", "password": "good password"}).json["token"]
    Hd, Hm = {"X-VIGIL-Key": tok_d}, {"X-VIGIL-Key": tok_m}
    r = C.get("/auth/site/home01/members", headers=Hd).json
    assert r["my_role"] == "owner" and r["setup_code"] == "K7Q2-M9XD", r
    roles = {m["email"]: m["role"] for m in r["members"]}
    assert roles == {"dad@example.com": "owner", "mom@example.com": "caregiver"}, roles
    assert C.get("/auth/site/home01/members", headers=Hm).json["setup_code"] == ""      # code only for owners
    dad_id = next(m["id"] for m in r["members"] if m["role"] == "owner")
    mom_id = next(m["id"] for m in r["members"] if m["role"] == "caregiver")
    assert C.post("/auth/site/home01/members/%d/remove" % dad_id, headers=Hm).status_code == 403
    assert C.post("/auth/site/home01/members/%d/remove" % mom_id, headers=Hd).json["status"] == "ok"
    assert C.get("/auth/me", headers=Hm).json["sites"] == []
    assert C.post("/auth/claim", json={"code": "K7Q2M9XD"}, headers=Hm).status_code == 409    # removed means removed
    invite = C.post("/auth/site/home01/invites", headers=Hd).json["code"]
    assert C.post("/auth/claim", json={"code": invite}, headers=Hm).json["role"] == "caregiver"
    assert C.post("/auth/delete", json={"password": "nope"}, headers=Hd).status_code == 401
    assert C.post("/auth/delete", json={"password": "new password 1"}, headers=Hd).json["status"] == "ok"
    assert C.post("/auth/login", json={"email": "dad@example.com", "password": "new password 1"}).status_code == 401
    assert C.get("/auth/me", headers=Hd).status_code == 401                              # old session is gone
    r = C.get("/auth/site/home01/members", headers=Hm).json
    assert r["my_role"] == "owner" and len(r["members"]) == 1, r                         # home passed to mom


def test_relay_reports_setup_progress():
    """SETUP_LIVE_V1: the box reports how far it got; only members can read it."""
    tok = C.post("/auth/login", json={"email": "mom@example.com", "password": "good password"}).json["token"]
    H = {"X-VIGIL-Key": tok}
    assert C.get("/auth/site/home01/relay", headers=H).json["box_online"] is False
    assert C.post("/relay/home01/status", json={"state": "no_camera"}, headers={"X-Relay-Key": "wrong"}).status_code == 403
    assert C.post("/relay/home01/status", json={"state": "no_camera", "wifi": "Sharma Home", "signal_dbm": -61},
                  headers={"X-Relay-Key": "streampass"}).json["status"] == "ok"
    r = C.get("/auth/site/home01/relay", headers=H).json
    assert r["box_online"] and r["state"] == "no_camera" and r["wifi"] == "Sharma Home" and r["signal_dbm"] == -61, r
    other = C.post("/auth/signup", json={"email": "x@example.com", "password": "good password", "name": "X"}).json["token"]
    assert C.get("/auth/site/home01/relay", headers={"X-VIGIL-Key": other}).status_code == 403
    # OPEN_SETUP_V1: only the owner can open the box's setup Wi-Fi; the box hears it once, with its next report
    assert C.post("/auth/site/home01/relay/open-setup", headers={"X-VIGIL-Key": other}).status_code == 403
    role = C.get("/auth/site/home01/members", headers=H).json["my_role"]
    r = C.post("/auth/site/home01/relay/open-setup", headers=H)
    if role != "owner":
        assert r.status_code == 403
        return
    assert r.json["box_online"] is True
    assert C.get("/auth/site/home01/relay", headers=H).json["setup_requested"] is True
    k = {"X-Relay-Key": "streampass"}
    assert C.post("/relay/home01/status", json={"state": "sending"}, headers=k).json["open_setup"] is True
    assert C.post("/relay/home01/status", json={"state": "sending"}, headers=k).json["open_setup"] is False
    assert C.get("/auth/site/home01/members", headers=H).json["setup_code"]     # the owner sees the box password
    # WIFI_FROM_APP_V1: the owner saves a Wi-Fi on the online box; it goes out once, with the next report
    assert C.post("/auth/site/home01/relay/wifi", json={"ssid": "Hospital", "password": "short"}, headers=H).status_code == 400
    assert C.post("/auth/site/home01/relay/wifi", json={"ssid": "Hospital", "password": "x"}, headers={"X-VIGIL-Key": other}).status_code == 403
    assert C.post("/auth/site/home01/relay/wifi", json={"ssid": "Hospital", "password": "ward-7-guest"}, headers=H).json["status"] == "ok"
    got = C.post("/relay/home01/status", json={"state": "sending"}, headers=k).json["add_wifi"]
    assert got == [{"ssid": "Hospital", "password": "ward-7-guest"}], got
    assert C.post("/relay/home01/status", json={"state": "sending"}, headers=k).json["add_wifi"] == []
    # LOCATE_V1: any member can make the box flash; heard once
    assert C.post("/auth/site/home01/relay/locate", headers={"X-VIGIL-Key": other}).status_code == 403
    assert C.post("/auth/site/home01/relay/locate", headers=H).json["box_online"] is True
    assert C.post("/relay/home01/status", json={"state": "sending"}, headers=k).json["locate"] is True
    assert C.post("/relay/home01/status", json={"state": "sending"}, headers=k).json["locate"] is False


def test_problem_reports_and_fleet_digest():
    """REPORT_PROBLEM_V1 + FLEET_DIGEST_V1: a report from the app reaches the admins at once, with the
    box's state; once a day the admins get one email about every camera, problems first."""
    with gw.app.app_context():
        gw.db().execute("UPDATE users SET is_admin=1 WHERE email=?", ("mom@example.com",)); gw.db().commit()
    before = len(MAIL)
    tok = C.post("/auth/login", json={"email": "mom@example.com", "password": "good password"}).json["token"]
    H = {"X-VIGIL-Key": tok}
    # ADMIN_LOGIN_V1: signing in as an admin sends its own email a moment later; let it land before counting the next one
    assert wait_mail(before + 1) and "admin account was just signed in" in MAIL[-1][1].replace("\r\n ", " ") and MAIL[-1][0] == "mom@example.com"
    n = len(MAIL)
    r = C.post("/feedback", json={"text": "setup screen froze", "site_id": "home01", "app_version": "1.0 (14)",
                                  "errors": ["TypeError: x"]}, headers=H)
    assert r.json["status"] == "ok"
    assert wait_mail(n + 1) and "setup screen froze" in MAIL[-1][1] and MAIL[-1][0] == "mom@example.com"
    assert C.post("/feedback", json={"text": "x"}).status_code == 401
    gw._RELAY["home01"] = dict(gw._RELAY.get("home01") or {}, power_low_now=True, at=time.time())
    lines = gw.fleet_lines()
    assert any("home01" in l and "POWER LOW NOW" in l for l in lines), lines
    t = time.mktime((2026, 12, 5, gw.DIGEST_HOUR_UTC, 1, 0, 0, 0, 0)) - time.timezone
    n = len(MAIL)
    assert gw.fleet_digest(t) is True and gw.fleet_digest(t + 60) is False          # once a day, no request needed
    assert wait_mail(n + 1) and "need a look" in MAIL[-1][1]


def test_change_email():
    """SETTINGS_FREE_V1: password first, a code to the new address, the old one keeps working until then."""
    c = gw.app.test_client()
    import re
    tok = c.post("/auth/signup", json={"email": "old@x.test", "password": "longenough1", "name": "Olga"}).get_json()["token"]
    c.post("/auth/signup", json={"email": "taken@x.test", "password": "longenough1", "name": "Tom"})
    h = {"X-VIGIL-Key": tok}
    assert c.post("/auth/email", json={"email": "new@x.test", "password": "wrong"}, headers=h).status_code == 403
    assert c.post("/auth/email", json={"email": "taken@x.test", "password": "longenough1"}, headers=h).status_code == 409
    assert c.post("/auth/email", json={"email": "nope", "password": "longenough1"}, headers=h).status_code == 400
    n = len(MAIL)
    assert c.post("/auth/email", json={"email": "New@x.test", "password": "longenough1"}, headers=h).status_code == 200
    assert wait_mail(n + 1)
    code = next(m for m in (re.search(r"\b(\d{6})\b", str(x)) for x in MAIL[n:]) if m).group(1)
    assert c.get("/auth/profile", headers=h).get_json()["user"]["email"] == "old@x.test"      # nothing moved yet
    assert c.post("/auth/email", json={"code": "000000" if code != "000000" else "111111"}, headers=h).status_code == 400
    r = c.post("/auth/email", json={"code": code}, headers=h).get_json()
    assert r["user"]["email"] == "new@x.test" and r["user"]["email_verified"], r
    assert c.post("/auth/email", json={"code": code}, headers=h).status_code == 400           # once only
    assert c.post("/auth/login", json={"email": "new@x.test", "password": "longenough1"}).status_code == 200
    assert c.post("/auth/login", json={"email": "old@x.test", "password": "longenough1"}).status_code != 200


if __name__ == "__main__":
    test_everything()
    test_members_and_account_deletion()
    test_relay_reports_setup_progress()
    test_problem_reports_and_fleet_digest()
    test_change_email()
    print("ok: %d emails sent" % len(MAIL))
    smtp.stop()
