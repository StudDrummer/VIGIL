"""
VIGIL cloud gateway.

One public front door for every VIGIL site (one site = one camera's pipeline,
running in its own container). It does four jobs:

  1. Accounts: caregivers sign in with email and password and get a token.
  2. Access control: a token only reaches the sites its user was granted.
     The app sends the token in the same header it used for the Jetson key
     (X-VIGIL-Key), so the app's requests work unchanged.
  3. Proxy: /s/<site_id>/<path> is forwarded to that site's server with the
     site's private key. Sites are never exposed to the internet themselves.
  4. Watchdog: if a site stops hearing from its camera, everyone on that
     site gets a "monitoring offline" push, and another when it recovers.

Config:  $VIGIL_CONFIG/sites.json  (written by vigilctl.py)
Data:    $VIGIL_DATA/gateway.db    (users, tokens, grants, audit log)
"""
import hashlib
import hmac
import json
import os
import secrets
import shutil
import sqlite3
import threading
import time
from datetime import datetime, timezone
from functools import wraps

import requests
from flask import Flask, Response, g, jsonify, request, stream_with_context
from werkzeug.security import check_password_hash, generate_password_hash

CONFIG_DIR = os.environ.get("VIGIL_CONFIG", "/config")
DATA_DIR = os.environ.get("VIGIL_DATA", "/data")
SITES_FILE = os.path.join(CONFIG_DIR, "sites.json")
DB_PATH = os.path.join(DATA_DIR, "gateway.db")
TOKEN_DAYS = int(os.environ.get("VIGIL_TOKEN_DAYS", "365"))
NTFY_SERVER = os.environ.get("VIGIL_NTFY_SERVER", "https://ntfy.sh").rstrip("/")
OFFLINE_AFTER_S = int(os.environ.get("VIGIL_OFFLINE_AFTER_S", "180"))

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = 2 * 1024 * 1024

HOP = {"connection", "keep-alive", "proxy-authenticate", "proxy-authorization", "te",
       "trailers", "transfer-encoding", "upgrade", "content-length", "content-encoding", "host"}


# ---------------------------------------------------------------- storage
def db():
    if "db" not in g:
        g.db = sqlite3.connect(DB_PATH, timeout=10)
        g.db.row_factory = sqlite3.Row
    return g.db


@app.teardown_appcontext
def _close(_exc):
    d = g.pop("db", None)
    if d is not None:
        d.close()


def init_db():
    os.makedirs(DATA_DIR, exist_ok=True)
    c = sqlite3.connect(DB_PATH)
    c.executescript("""
    PRAGMA journal_mode=WAL;
    CREATE TABLE IF NOT EXISTS users (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        email TEXT UNIQUE NOT NULL,
        name TEXT,
        pw_hash TEXT NOT NULL,
        is_admin INTEGER DEFAULT 0,
        created_at TEXT DEFAULT (datetime('now')),
        disabled INTEGER DEFAULT 0);
    CREATE TABLE IF NOT EXISTS tokens (
        token_hash TEXT PRIMARY KEY,
        user_id INTEGER NOT NULL,
        created_at REAL NOT NULL,
        expires_at REAL NOT NULL,
        device TEXT);
    CREATE TABLE IF NOT EXISTS grants (
        user_id INTEGER NOT NULL,
        site_id TEXT NOT NULL,
        role TEXT DEFAULT 'caregiver',
        PRIMARY KEY (user_id, site_id));
    CREATE TABLE IF NOT EXISTS audit (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        at TEXT DEFAULT (datetime('now')),
        user_id INTEGER, site_id TEXT, action TEXT, ip TEXT);
    CREATE TABLE IF NOT EXISTS login_fail (
        key TEXT, at REAL);
    CREATE TABLE IF NOT EXISTS reset_codes (
        email TEXT PRIMARY KEY, code_hash TEXT, expires REAL, tries INTEGER DEFAULT 0);
    CREATE TABLE IF NOT EXISTS site_state (
        site_id TEXT PRIMARY KEY, last_alert_id INTEGER);
    CREATE TABLE IF NOT EXISTS verify_codes (
        user_id INTEGER PRIMARY KEY, code_hash TEXT, expires REAL, tries INTEGER DEFAULT 0);
    CREATE TABLE IF NOT EXISTS push_tokens (
        token TEXT PRIMARY KEY, user_id INTEGER NOT NULL, env TEXT DEFAULT 'production',
        created REAL, last_ok REAL);
    CREATE TABLE IF NOT EXISTS site_names (
        site_id TEXT PRIMARY KEY, name TEXT, home TEXT);
    CREATE TABLE IF NOT EXISTS site_prefs (
        site_id TEXT NOT NULL, key TEXT NOT NULL, value TEXT, PRIMARY KEY (site_id, key));
    CREATE TABLE IF NOT EXISTS home_links (
        site_id TEXT NOT NULL, person_id TEXT NOT NULL, key TEXT NOT NULL, name TEXT,
        PRIMARY KEY (site_id, person_id));
    CREATE TABLE IF NOT EXISTS email_change (
        user_id INTEGER PRIMARY KEY, email TEXT NOT NULL, code_hash TEXT NOT NULL, expires REAL NOT NULL,
        tries INTEGER NOT NULL DEFAULT 0);
    CREATE TABLE IF NOT EXISTS home_seen (
        site_id TEXT NOT NULL, person_id TEXT NOT NULL, field TEXT NOT NULL, h TEXT NOT NULL,
        PRIMARY KEY (site_id, person_id, field));
    CREATE TABLE IF NOT EXISTS home_value (
        key TEXT NOT NULL, field TEXT NOT NULL, h TEXT NOT NULL, PRIMARY KEY (key, field));
    CREATE TABLE IF NOT EXISTS home_gone (
        key TEXT NOT NULL, site_id TEXT NOT NULL, PRIMARY KEY (key, site_id));
    CREATE TABLE IF NOT EXISTS invites (
        id INTEGER PRIMARY KEY AUTOINCREMENT, code_hash TEXT UNIQUE NOT NULL, sites TEXT NOT NULL, by_user INTEGER NOT NULL,
        created REAL NOT NULL, expires REAL NOT NULL, used_at REAL, used_by INTEGER);
    """)
    # SINGLE_USE_CODE_V1: a camera that already has an owner has used up its card's code
    c.execute("INSERT OR IGNORE INTO site_prefs (site_id, key, value) "
              "SELECT DISTINCT site_id, 'claimed_at', 'before' FROM grants WHERE role='owner'")
    cols = {r[1] for r in c.execute("PRAGMA table_info(users)")}
    for col, typ in (("phone", "TEXT"), ("email_alerts", "INTEGER DEFAULT 1")):   # ACCOUNTS_V1
        if col not in cols:
            c.execute("ALTER TABLE users ADD COLUMN %s %s" % (col, typ))
    if "email_verified" not in cols:                                   # VERIFY_EMAIL_V1
        c.execute("ALTER TABLE users ADD COLUMN email_verified INTEGER DEFAULT 0")
        c.execute("UPDATE users SET email_verified=1")                 # accounts from before this check
    c.commit()
    c.close()


_SITES = {"mtime": 0, "data": {}}


def sites():
    """sites.json is re-read when vigilctl changes it; no restart needed."""
    try:
        m = os.path.getmtime(SITES_FILE)
    except OSError:
        return {}
    if m != _SITES["mtime"]:
        with open(SITES_FILE) as f:
            _SITES["data"] = {s["id"]: s for s in json.load(f).get("sites", [])}
        _SITES["mtime"] = m
    return _SITES["data"]


def _h(token):
    return hashlib.sha256(token.encode()).hexdigest()


def audit(action, site_id=None, user_id=None):
    try:
        db().execute("INSERT INTO audit (user_id, site_id, action, ip) VALUES (?,?,?,?)",
                     (user_id if user_id is not None else getattr(g, "user_id", None), site_id, action,
                      request.headers.get("X-Forwarded-For", request.remote_addr)))
        db().commit()
    except Exception:
        pass


# ---------------------------------------------------------------- auth
def _token_from_request():
    t = request.headers.get("X-VIGIL-Key") or request.headers.get("Authorization", "").replace("Bearer ", "")
    return t or request.args.get("token", "")


def require_user(f):
    @wraps(f)
    def inner(*a, **kw):
        tok = _token_from_request()
        if not tok:
            return jsonify({"status": "error", "reason": "sign in required"}), 401
        row = db().execute(
            "SELECT t.user_id, t.expires_at, u.is_admin, u.disabled FROM tokens t JOIN users u ON u.id=t.user_id "
            "WHERE t.token_hash=?", (_h(tok),)).fetchone()
        if not row or row["expires_at"] < time.time() or row["disabled"]:
            return jsonify({"status": "error", "reason": "session expired, sign in again"}), 401
        g.user_id = row["user_id"]
        g.is_admin = bool(row["is_admin"])
        # SLIDING_SESSION_V1: a phone that keeps using VIGIL stays signed in; only
        # one unused for the whole period has to sign in again.
        if row["expires_at"] - time.time() < (TOKEN_DAYS - 1) * 86400:
            db().execute("UPDATE tokens SET expires_at=? WHERE token_hash=?", (time.time() + TOKEN_DAYS * 86400, _h(tok)))
            db().commit()
        return f(*a, **kw)
    return inner


def user_sites(user_id, is_admin):
    all_sites = sites()
    if is_admin:
        return list(all_sites.values())
    ids = [r["site_id"] for r in db().execute("SELECT site_id FROM grants WHERE user_id=?", (user_id,))]
    return [all_sites[i] for i in ids if i in all_sites]


def _site_names():
    """SITE_NAMES_V1: names and homes the family chose in the app (override vigilctl's)."""
    try:
        c = sqlite3.connect(DB_PATH, timeout=10)
        rows = {r[0]: (r[1], r[2]) for r in c.execute("SELECT site_id, name, home FROM site_names")}
        c.close()
        return rows
    except Exception:
        return {}


PLANS = ("pilot", "trial", "active", "past_due", "cancelled")


def _site_prefs(site_id=None):
    """PRIVACY_LOCK_V1 / PLAN_V1: per-camera choices kept by the gateway.
    video_locked: "1" means nobody is sent video from this camera, only stick figures.
    plan / plan_until: what the home is on. Never used to switch monitoring off."""
    try:
        c = sqlite3.connect(DB_PATH, timeout=10)
        rows = c.execute("SELECT site_id, key, value FROM site_prefs" + (" WHERE site_id=?" if site_id else ""),
                         (site_id,) if site_id else ()).fetchall()
        c.close()
    except Exception:
        return {}
    out = {}
    for sid, k, v in rows:
        out.setdefault(sid, {})[k] = v
    return out.get(site_id, {}) if site_id else out


def _set_pref(site_id, key, value):
    db().execute("INSERT OR REPLACE INTO site_prefs (site_id, key, value) VALUES (?,?,?)", (site_id, key, value))
    db().commit()


_SENSORS = {}             # SENSOR_OFFLINE_V1: camera id -> its room sensors, as last checked


def public_site(s, _names=None, _prefs=None):
    st = _STATUS.get(s["id"], {})
    nm, hm = (_names if _names is not None else _site_names()).get(s["id"], (None, None))
    pf = (_prefs if _prefs is not None else _site_prefs()).get(s["id"], {})
    return {"id": s["id"], "name": nm or s.get("name", s["id"]), "home": hm if hm is not None else s.get("home", ""),
            "room": s.get("room", ""), "timezone": s.get("timezone", ""),
            "ntfy_topic": s.get("ntfy_topic", ""), "online": st.get("online"),
            "sensors": [{k: x[k] for k in ("id", "room", "online", "quiet_min")} for x in _SENSORS.get(s["id"], [])],   # SENSOR_OFFLINE_V1
            "last_seen": st.get("last_seen"), "url_path": "/s/%s" % s["id"],
            "video_locked": pf.get("video_locked") == "1",
            "no_box": bool(s.get("remote") or s.get("no_box")),      # SETUP_NOBOX_V1
            "box": pf.get("box_of") if pf.get("box_of") in sites() else s["id"],      # MULTI_CAM_V1
            "plan": pf.get("plan") if pf.get("plan") in PLANS else "pilot", "plan_until": pf.get("plan_until") or None,
            # CONSENT_V1: who agreed to this camera, and when (shown to everyone on the camera)
            "consent_at": pf.get("consent_at") or None, "consent_who": pf.get("consent_who") or "",
            "consent_notice": pf.get("consent_notice") == "1"}


_DUMMY_HASH = generate_password_hash("vigil-not-a-real-password")


def _fails_since(key, seconds):
    return db().execute("SELECT COUNT(*) FROM login_fail WHERE key=? AND at>?", (key, time.time() - seconds)).fetchone()[0]


def _too_many_fails(key):
    cutoff = time.time() - 15 * 60
    db().execute("DELETE FROM login_fail WHERE at < ? AND (key NOT LIKE 'acct|%' AND key NOT LIKE 'forgotmail|%' OR at < ?)",
                 (cutoff, time.time() - 86400))
    n = db().execute("SELECT COUNT(*) FROM login_fail WHERE key=?", (key,)).fetchone()[0]
    return n >= 10


@app.route("/health")
def health():
    return jsonify({"status": "ok", "service": "vigil-gateway", "sites": len(sites())})


@app.route("/auth/login", methods=["POST"])
def login():
    body = request.get_json(silent=True) or {}
    email = (body.get("email") or "").strip().lower()
    pw = str(body.get("password") or "")
    ip = request.headers.get("X-Forwarded-For", request.remote_addr) or ""
    key = "%s|%s" % (email, ip.split(",")[0])
    if _too_many_fails(key):
        return jsonify({"status": "error", "reason": "too many attempts, wait 15 minutes"}), 429
    # SECURITY_V1: an account under attack from many addresses gets one try a minute (never a lockout,
    # so the real person still gets in after a short wait)
    if _fails_since("acct|" + email, 3600) >= 30 and _fails_since("acct|" + email, 60) > 0:
        return jsonify({"status": "error", "reason": "too many attempts on this account, wait a minute and try again"}), 429
    u = db().execute("SELECT * FROM users WHERE email=?", (email,)).fetchone()
    ok = check_password_hash(u["pw_hash"] if u else _DUMMY_HASH, pw)   # same work whether or not the account exists
    if not u or u["disabled"] or not ok:
        db().execute("INSERT INTO login_fail VALUES (?,?)", (key, time.time()))
        db().execute("INSERT INTO login_fail VALUES (?,?)", ("acct|" + email, time.time()))
        db().commit()
        return jsonify({"status": "error", "reason": "wrong email or password"}), 401
    tok = secrets.token_urlsafe(32)
    now = time.time()
    db().execute("INSERT INTO tokens VALUES (?,?,?,?,?)",
                 (_h(tok), u["id"], now, now + TOKEN_DAYS * 86400, (body.get("device") or "")[:80]))
    db().commit()
    audit("login", user_id=u["id"])
    if u["is_admin"]:            # ADMIN_LOGIN_V1: an admin sees every home, so a sign-in nobody expected must be noticed
        send_email(u["email"], "VIGIL: your admin account was just signed in to",
                   "Someone signed in to your VIGIL admin account from %s.\n\nIf this was you, do nothing. If not, open VIGIL, "
                   "choose Forgot password and set a new one: that signs out every phone.\n\n- VIGIL" % (ip.split(",")[0] or "an unknown address"))
    return jsonify({"status": "ok", "token": tok,
                    "user": _user_json(u),
                    "sites": [public_site(s) for s in user_sites(u["id"], bool(u["is_admin"]))]})


# ---------------------------------------------------------------- ACCOUNTS_V1
# Families create their own account in the app, then add a camera with the
# setup code printed on its card. Passwords are stored only as salted hashes.
import re as _re
import smtplib
from email.message import EmailMessage

SMTP = {k: os.environ.get("VIGIL_SMTP_" + k.upper(), "") for k in ("host", "port", "user", "password", "from")}
EMAIL_RE = _re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def email_enabled():
    return bool(SMTP["host"] and SMTP["from"])


def send_email(to, subject, body, wait=False):
    """Plain-text email through the configured SMTP account. Never raises."""
    if not email_enabled() or not to:
        return False

    def _go():
        try:
            m = EmailMessage()
            m["From"], m["To"], m["Subject"] = SMTP["from"], to, subject
            m.set_content(body)
            port = int(SMTP["port"] or 587)
            if port == 465:
                srv = smtplib.SMTP_SSL(SMTP["host"], port, timeout=20)
            else:
                srv = smtplib.SMTP(SMTP["host"], port, timeout=20)
                srv.ehlo()
                try:
                    srv.starttls()
                    srv.ehlo()
                except smtplib.SMTPNotSupportedError:
                    pass
            if SMTP["user"]:
                srv.login(SMTP["user"], SMTP["password"])
            srv.send_message(m)
            srv.quit()
            return True
        except Exception as e:
            print("[EMAIL] failed to %s: %s" % (to, e), flush=True)
            return False
    if wait:
        return _go()
    threading.Thread(target=_go, daemon=True).start()
    return True


def _new_token(user_id, device=""):
    tok = secrets.token_urlsafe(32)
    now = time.time()
    db().execute("INSERT INTO tokens VALUES (?,?,?,?,?)", (_h(tok), user_id, now, now + TOKEN_DAYS * 86400,
                                                          (device or "")[:80]))
    db().commit()
    return tok


def _user_json(u):
    return {"email": u["email"], "name": u["name"], "phone": u["phone"] if "phone" in u.keys() else None,
            "email_alerts": bool(u["email_alerts"]) if "email_alerts" in u.keys() else True,
            "email_verified": bool(u["email_verified"]) if "email_verified" in u.keys() else True,
            "is_admin": bool(u["is_admin"])}


@app.route("/auth/signup", methods=["POST"])
def signup():
    body = request.get_json(silent=True) or {}
    email = (body.get("email") or "").strip().lower()
    pw = str(body.get("password") or "")
    name = (body.get("name") or "").strip()[:60]
    phone = (body.get("phone") or "").strip()[:30]
    ip = (request.headers.get("X-Forwarded-For", request.remote_addr) or "").split(",")[0]
    if _too_many_fails("signup|" + ip):
        return jsonify({"status": "error", "reason": "too many attempts, wait 15 minutes"}), 429
    if not EMAIL_RE.match(email):
        return jsonify({"status": "error", "reason": "please enter a valid email address"}), 400
    if len(pw) < 8:
        return jsonify({"status": "error", "reason": "use a password of at least 8 characters"}), 400
    if not name:
        return jsonify({"status": "error", "reason": "please enter your name"}), 400
    if db().execute("SELECT 1 FROM users WHERE email=?", (email,)).fetchone():
        db().execute("INSERT INTO login_fail VALUES (?,?)", ("signup|" + ip, time.time()))
        db().commit()
        return jsonify({"status": "error", "reason": "an account with this email already exists; sign in instead"}), 409
    # Without email set up on the server nobody could receive a code, so the
    # address is taken as given; otherwise it must be confirmed with a code.
    db().execute("INSERT INTO users (email, name, pw_hash, phone, email_verified) VALUES (?,?,?,?,?)",
                 (email, name, generate_password_hash(pw), phone, 0 if email_enabled() else 1))
    db().commit()
    u = db().execute("SELECT * FROM users WHERE email=?", (email,)).fetchone()
    audit("signup", user_id=u["id"])
    if email_enabled():
        _send_verify_code(u, welcome=True)
    return jsonify({"status": "ok", "token": _new_token(u["id"], body.get("device")),
                    "user": _user_json(u), "sites": []})


# ---------------------------------------------------------------- email check (VERIFY_EMAIL_V1)
def _send_verify_code(u, welcome=False):
    code = "%06d" % secrets.randbelow(1000000)
    db().execute("INSERT OR REPLACE INTO verify_codes VALUES (?,?,?,0)", (u["id"], _h(code), time.time() + 86400))
    db().commit()
    hello = ("Hi %s,\n\nWelcome to VIGIL. " % (u["name"] or "there")) if welcome else ""
    return send_email(u["email"], "Your VIGIL code: %s" % code,
                      hello + "Your code to confirm this email address is %s\n\n"
                      "Type it in the VIGIL app. It works for 24 hours. VIGIL sends fall alerts only to "
                      "confirmed addresses.\n\nIf you did not make a VIGIL account, ignore this email.\n\n- VIGIL" % code)


@app.route("/auth/verify", methods=["POST"])
@require_user
def verify_email():
    code = _re.sub(r"[^0-9]", "", (request.get_json(silent=True) or {}).get("code") or "")
    r = db().execute("SELECT * FROM verify_codes WHERE user_id=?", (g.user_id,)).fetchone()
    if not r or r["expires"] < time.time() or r["tries"] >= 5:
        return jsonify({"status": "error", "reason": "that code has expired; tap Send a new code"}), 400
    if not secrets.compare_digest(r["code_hash"], _h(code)):
        db().execute("UPDATE verify_codes SET tries=tries+1 WHERE user_id=?", (g.user_id,))
        db().commit()
        return jsonify({"status": "error", "reason": "that code is not right"}), 400
    db().execute("UPDATE users SET email_verified=1 WHERE id=?", (g.user_id,))
    db().execute("DELETE FROM verify_codes WHERE user_id=?", (g.user_id,))
    db().commit()
    audit("email_verified")
    u = db().execute("SELECT * FROM users WHERE id=?", (g.user_id,)).fetchone()
    return jsonify({"status": "ok", "user": _user_json(u)})


@app.route("/auth/verify/resend", methods=["POST"])
@require_user
def verify_resend():
    key = "verify|%s" % g.user_id
    if _too_many_fails(key):
        return jsonify({"status": "error", "reason": "too many codes asked for, wait 15 minutes"}), 429
    if not email_enabled():
        return jsonify({"status": "error", "reason": "email is not set up on this VIGIL server yet"}), 503
    db().execute("INSERT INTO login_fail VALUES (?,?)", (key, time.time()))
    db().commit()
    u = db().execute("SELECT * FROM users WHERE id=?", (g.user_id,)).fetchone()
    if u["email_verified"]:
        return jsonify({"status": "ok", "already": True})
    _send_verify_code(u)
    return jsonify({"status": "ok"})


def _normalise_code(code):
    return _re.sub(r"[^A-Z0-9]", "", (code or "").upper())


# SINGLE_USE_CODE_V1: the code on the card makes one person the owner, once. It is printed on the box, so it must
# never again be a way to see a home's camera. Everyone else joins with an invite that an owner makes in the app:
# it works once, for three days, and only while the person who made it is still an owner.
INVITE_S = 3 * 86400
MAX_INVITES = 10
CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"     # no 0/O or 1/I mix-ups


def _tell_owners_joined(site_ids, was):
    """MEMBERS_V1: owners always know who joined."""
    me_ = db().execute("SELECT name, email FROM users WHERE id=?", (g.user_id,)).fetchone()
    owners = {}
    for sid in site_ids:
        for o in db().execute("SELECT u.id, u.email FROM grants gr JOIN users u ON u.id=gr.user_id "
                              "WHERE gr.site_id=? AND gr.role='owner' AND u.disabled=0 AND u.id<>?", (sid, g.user_id)):
            owners.setdefault((o[0], o[1]), []).append(_room_name(sid))
    for (_, email), rooms in owners.items():
        where = ", ".join(rooms)
        send_email(email, "VIGIL: %s joined %s" % (me_["name"] or me_["email"], where),
                   "%s (%s) used %s to join '%s' and can now see its camera and alerts.\n\n"
                   "If you did not expect this, open VIGIL > Settings > People with access and remove them."
                   % (me_["name"] or "Someone", me_["email"], was, where))
    if owners:                             # no names in a push (the website's promise)
        ids = [i for i, _ in owners]
        threading.Thread(target=lambda: send_apns(ids, "Someone joined your home on VIGIL",
                         "They can now see the camera and alerts. Open Settings, People with access.", site_id=site_ids[0],
                         kind="status"), daemon=True).start()


def _use_invite(code):
    """Site ids this invite opens for the signed-in person, or [] when it is not (or no longer) good."""
    r = db().execute("SELECT * FROM invites WHERE code_hash=? AND used_at IS NULL AND expires>?",
                     (_h("invite|" + code), time.time())).fetchone()
    if not r:
        return []
    maker = db().execute("SELECT is_admin FROM users WHERE id=? AND disabled=0", (r["by_user"],)).fetchone()
    ids = [x for x in json.loads(r["sites"]) if x in sites() and maker and (maker["is_admin"] or _role(x, r["by_user"]) == "owner")]
    if not ids or all(_role(x) for x in ids):
        return ids                                       # nothing new for this person: the invite stays unused
    n = db().execute("UPDATE invites SET used_at=?, used_by=? WHERE id=? AND used_at IS NULL",
                     (time.time(), g.user_id, r["id"])).rowcount
    if not n:
        db().rollback()                                  # someone else used it in this same moment
        return []
    for x in ids:
        db().execute("INSERT OR IGNORE INTO grants VALUES (?,?,'caregiver')", (g.user_id, x))
    db().commit()
    for x in ids:
        audit("invite_used", site_id=x)
    _tell_owners_joined(ids, "your invite")
    return ids


@app.route("/auth/claim", methods=["POST"])
@require_user
def claim_camera():
    """Add a camera to this account: the setup code from a new camera's card, or an owner's invite."""
    body = request.get_json(silent=True) or {}
    code = _normalise_code(str(body.get("code") or ""))
    key = "claim|%s" % g.user_id
    ipkey = "claimip|" + (request.headers.get("X-Forwarded-For", request.remote_addr) or "").split(",")[0]
    if _too_many_fails(key) or _fails_since(ipkey, 900) >= 40:       # new accounts are free, so the address counts too
        return jsonify({"status": "error", "reason": "too many wrong codes, wait 15 minutes"}), 429

    def refuse(reason, status):
        db().execute("INSERT INTO login_fail VALUES (?,?)", (key, time.time()))
        db().execute("INSERT INTO login_fail VALUES (?,?)", (ipkey, time.time()))
        db().commit()
        return jsonify({"status": "error", "reason": reason}), status
    site = next((s for s in sites().values() if code and _normalise_code(s.get("setup_code")) == code), None)
    if site and not _role(site["id"]):
        # one statement decides who is first, so two phones at the same moment cannot both become owner
        first = db().execute("INSERT OR IGNORE INTO site_prefs (site_id, key, value) VALUES (?,'claimed_at',?)",
                             (site["id"], time.strftime("%Y-%m-%d", time.gmtime()))).rowcount
        if not first or db().execute("SELECT 1 FROM grants WHERE site_id=? AND role='owner'", (site["id"],)).fetchone():
            db().commit()
            audit("claim_refused", site_id=site["id"])
            return refuse("This card's code has already been used. Ask the person who set up the camera to open VIGIL, "
                          "Settings, People with access, and tap Invite family.", 409)
        db().execute("INSERT INTO grants VALUES (?,?,'owner')", (g.user_id, site["id"]))
        db().commit()
        audit("claim", site_id=site["id"])
    elif not site:
        ids = _use_invite(code) if code else []
        if not ids:
            return refuse("that code was not recognised, or the invite was already used or has expired; "
                          "check it and try again", 404)
        site = sites()[ids[0]]
    return jsonify({"status": "ok", "site": public_site(site), "role": _role(site["id"]) or "caregiver",
                    "sites": [public_site(s) for s in user_sites(g.user_id, g.is_admin)]})


@app.route("/auth/site/<site_id>/invites", methods=["GET", "POST"])
@require_user
def site_invites(site_id):
    """SINGLE_USE_CODE_V1: an owner makes a one-time invite for this camera, or (home: true) for every room of
    the home they own. The code is shown once; only its hash is kept."""
    if site_id not in sites() or not (_role(site_id) == "owner" or g.is_admin):
        return jsonify({"status": "error", "reason": "only the owner can invite people"}), 403
    now = time.time()
    db().execute("DELETE FROM invites WHERE expires<?", (now - 30 * 86400,))
    db().commit()
    open_ = [r for r in db().execute("SELECT * FROM invites WHERE used_at IS NULL AND expires>? ORDER BY id", (now,))
             if site_id in json.loads(r["sites"])]
    if request.method == "GET":
        return jsonify({"status": "ok", "invites": [{"id": r["id"], "expires": r["expires"], "rooms": len(json.loads(r["sites"]))}
                                                    for r in open_]})
    if len(open_) >= MAX_INVITES:
        return jsonify({"status": "error", "reason": "there are already %d unused invites; cancel one first" % len(open_)}), 409
    ids = [site_id]
    if (request.get_json(silent=True) or {}).get("home"):
        ids += [x for x in _home_groups().get(site_id, []) if x != site_id and (g.is_admin or _role(x) == "owner")]
    cards = {_normalise_code(s.get("setup_code")) for s in sites().values()}
    while True:
        code = "".join(secrets.choice(CODE_ALPHABET) for _ in range(8))
        if code not in cards:
            break
    db().execute("INSERT INTO invites (code_hash, sites, by_user, created, expires) VALUES (?,?,?,?,?)",
                 (_h("invite|" + code), json.dumps(ids), g.user_id, now, now + INVITE_S))
    db().commit()
    audit("invite_made", site_id=site_id)
    return jsonify({"status": "ok", "code": code[:4] + "-" + code[4:], "expires": now + INVITE_S,
                    "rooms": [_room_name(x) for x in ids]})


@app.route("/auth/site/<site_id>/invites/cancel", methods=["POST"])
@require_user
def site_invites_cancel(site_id):
    """Every unused invite that opens this camera stops working now."""
    if not (_role(site_id) == "owner" or g.is_admin):
        return jsonify({"status": "error", "reason": "only the owner can do this"}), 403
    ids = [r["id"] for r in db().execute("SELECT id, sites FROM invites WHERE used_at IS NULL AND expires>?", (time.time(),))
           if site_id in json.loads(r["sites"])]
    for i in ids:
        db().execute("DELETE FROM invites WHERE id=? AND used_at IS NULL", (i,))
    db().commit()
    audit("invites_cancelled", site_id=site_id)
    return jsonify({"status": "ok", "cancelled": len(ids)})


@app.route("/auth/profile", methods=["GET", "POST"])
@require_user
def profile():
    if request.method == "POST":
        body = request.get_json(silent=True) or {}
        if "name" in body:
            db().execute("UPDATE users SET name=? WHERE id=?", ((body.get("name") or "").strip()[:60], g.user_id))
        if "phone" in body:
            db().execute("UPDATE users SET phone=? WHERE id=?", ((body.get("phone") or "").strip()[:30], g.user_id))
        if "email_alerts" in body:
            db().execute("UPDATE users SET email_alerts=? WHERE id=?", (1 if body.get("email_alerts") else 0, g.user_id))
        db().commit()
    u = db().execute("SELECT * FROM users WHERE id=?", (g.user_id,)).fetchone()
    return jsonify({"status": "ok", "user": _user_json(u)})


@app.route("/auth/test-email", methods=["POST"])
@require_user
def test_email():
    u = db().execute("SELECT * FROM users WHERE id=?", (g.user_id,)).fetchone()
    if not email_enabled():
        return jsonify({"status": "error", "reason": "email is not set up on this VIGIL server yet"}), 503
    ok = send_email(u["email"], "VIGIL test email",
                    "This is a test. Real VIGIL alerts will arrive at this address.\n\n- VIGIL", wait=True)
    return jsonify({"status": "ok" if ok else "error",
                    "reason": None if ok else "the email could not be sent; check the server's email settings"})


@app.route("/auth/forgot", methods=["POST"])
def forgot_password():
    body = request.get_json(silent=True) or {}
    email = (body.get("email") or "").strip().lower()
    ip = (request.headers.get("X-Forwarded-For", request.remote_addr) or "").split(",")[0]
    if _too_many_fails("forgot|" + ip):
        return jsonify({"status": "error", "reason": "too many attempts, wait 15 minutes"}), 429
    db().execute("INSERT INTO login_fail VALUES (?,?)", ("forgot|" + ip, time.time()))
    db().commit()
    u = db().execute("SELECT * FROM users WHERE email=? AND disabled=0", (email,)).fetchone()
    # SECURITY_V1: after 3 codes in a day, at most one new code every 10 minutes per account
    if u and (_fails_since("forgotmail|" + email, 86400) < 3 or _fails_since("forgotmail|" + email, 600) == 0):
        db().execute("INSERT INTO login_fail VALUES (?,?)", ("forgotmail|" + email, time.time()))
        code = "%06d" % secrets.randbelow(1000000)
        db().execute("INSERT OR REPLACE INTO reset_codes VALUES (?,?,?,0)", (email, _h(code), time.time() + 1800))
        db().commit()
        send_email(email, "Your VIGIL code: %s" % code,
                   "Your VIGIL password reset code is %s\n\nIt works for 30 minutes. If you did not ask for it, "
                   "you can ignore this email.\n\n- VIGIL" % code)
    # Same answer whether or not the account exists, so emails cannot be probed.
    return jsonify({"status": "ok", "email_enabled": email_enabled()})


@app.route("/auth/reset", methods=["POST"])
def reset_password():
    body = request.get_json(silent=True) or {}
    email = (body.get("email") or "").strip().lower()
    code = (body.get("code") or "").strip()
    new = body.get("new_password") or ""
    if len(new) < 8:
        return jsonify({"status": "error", "reason": "use a password of at least 8 characters"}), 400
    r = db().execute("SELECT * FROM reset_codes WHERE email=?", (email,)).fetchone()
    if not r or r["expires"] < time.time() or r["tries"] >= 5:
        return jsonify({"status": "error", "reason": "that code has expired; ask for a new one"}), 400
    if not secrets.compare_digest(r["code_hash"], _h(code)):
        db().execute("UPDATE reset_codes SET tries=tries+1 WHERE email=?", (email,))
        db().commit()
        return jsonify({"status": "error", "reason": "that code is not right"}), 400
    db().execute("UPDATE users SET pw_hash=?, email_verified=1 WHERE email=?", (generate_password_hash(new), email))
    db().execute("DELETE FROM reset_codes WHERE email=?", (email,))
    u = db().execute("SELECT * FROM users WHERE email=?", (email,)).fetchone()
    db().execute("DELETE FROM tokens WHERE user_id=?", (u["id"],))
    db().execute("DELETE FROM login_fail WHERE key IN (?,?)", ("acct|" + u["email"], "forgotmail|" + u["email"]))
    db().commit()
    audit("password_reset", user_id=u["id"])
    return jsonify({"status": "ok", "token": _new_token(u["id"], body.get("device")), "user": _user_json(u),
                    "sites": [public_site(s) for s in user_sites(u["id"], bool(u["is_admin"]))]})


@app.route("/auth/logout", methods=["POST"])
@require_user
def logout():
    db().execute("DELETE FROM tokens WHERE token_hash=?", (_h(_token_from_request()),))
    db().commit()
    return jsonify({"status": "ok"})


@app.route("/auth/me")
@require_user
def me():
    u = db().execute("SELECT * FROM users WHERE id=?", (g.user_id,)).fetchone()
    return jsonify({"status": "ok", "user": _user_json(u),
                    "sites": [public_site(s) for s in user_sites(g.user_id, g.is_admin)]})


@app.route("/auth/password", methods=["POST"])
@require_user
def change_password():
    body = request.get_json(silent=True) or {}
    new = body.get("new_password") or ""
    if len(new) < 8:
        return jsonify({"status": "error", "reason": "use at least 8 characters"}), 400
    u = db().execute("SELECT pw_hash FROM users WHERE id=?", (g.user_id,)).fetchone()
    if not check_password_hash(u["pw_hash"], body.get("old_password") or ""):
        return jsonify({"status": "error", "reason": "current password is wrong"}), 401
    db().execute("UPDATE users SET pw_hash=? WHERE id=?", (generate_password_hash(new), g.user_id))
    db().execute("DELETE FROM tokens WHERE user_id=? AND token_hash<>?", (g.user_id, _h(_token_from_request())))
    db().commit()
    audit("password_changed")
    return jsonify({"status": "ok"})


# SETTINGS_FREE_V1: the sign-in email can be changed. Alerts keep going to the old address until the new one is
# confirmed with a code, so a typing mistake never cuts someone off from fall alerts.
@app.route("/auth/email", methods=["POST"])
@require_user
def change_email():
    body = request.get_json(silent=True) or {}
    u = db().execute("SELECT * FROM users WHERE id=?", (g.user_id,)).fetchone()
    key = "email|%s" % g.user_id
    if body.get("code"):
        r = db().execute("SELECT * FROM email_change WHERE user_id=?", (g.user_id,)).fetchone()
        if not r or r["expires"] < time.time() or r["tries"] >= 5:
            return jsonify({"status": "error", "reason": "that code has expired; start again"}), 400
        if not secrets.compare_digest(r["code_hash"], _h(_re.sub(r"[^0-9]", "", str(body["code"])))):
            db().execute("UPDATE email_change SET tries=tries+1 WHERE user_id=?", (g.user_id,))
            db().commit()
            return jsonify({"status": "error", "reason": "that code is not right"}), 400
        if db().execute("SELECT 1 FROM users WHERE email=? AND id<>?", (r["email"], g.user_id)).fetchone():
            return jsonify({"status": "error", "reason": "another account uses that email"}), 409
        db().execute("UPDATE users SET email=?, email_verified=1 WHERE id=?", (r["email"], g.user_id))
        db().execute("DELETE FROM email_change WHERE user_id=?", (g.user_id,))
        db().commit()
        audit("email_changed")
        send_email(u["email"], "Your VIGIL email was changed",
                   "Your VIGIL account now uses %s. Alerts and sign-in use that address.\n\n"
                   "If this was not you, write to hello@vigilhealth.me straight away.\n\n- VIGIL" % r["email"])
        u = db().execute("SELECT * FROM users WHERE id=?", (g.user_id,)).fetchone()
        return jsonify({"status": "ok", "user": _user_json(u)})
    if _too_many_fails(key):
        return jsonify({"status": "error", "reason": "too many tries, wait 15 minutes"}), 429
    db().execute("INSERT INTO login_fail VALUES (?,?)", (key, time.time()))
    db().commit()
    if not check_password_hash(u["pw_hash"], str(body.get("password") or "")):
        return jsonify({"status": "error", "reason": "that password is not right"}), 403
    new = str(body.get("email") or "").strip().lower()
    if not EMAIL_RE.match(new):
        return jsonify({"status": "error", "reason": "please enter a valid email address"}), 400
    if db().execute("SELECT 1 FROM users WHERE email=?", (new,)).fetchone():
        return jsonify({"status": "error", "reason": "another account uses that email" if new != u["email"] else "that is already your email"}), 409
    if not email_enabled():
        return jsonify({"status": "error", "reason": "email is not set up on this VIGIL server yet"}), 503
    code = "%06d" % secrets.randbelow(1000000)
    db().execute("INSERT OR REPLACE INTO email_change VALUES (?,?,?,?,0)", (g.user_id, new, _h(code), time.time() + 3600))
    db().commit()
    send_email(new, "Your VIGIL code: %s" % code,
               "Your code to use this address with VIGIL is %s\n\nType it in the VIGIL app within an hour. "
               "If you did not ask for this, ignore this email.\n\n- VIGIL" % code)
    return jsonify({"status": "ok", "sent": new})


# MEMBERS_V1: who can see a camera, and removing them.
def _role(site_id, user_id=None):
    r = db().execute("SELECT role FROM grants WHERE user_id=? AND site_id=?",
                     (g.user_id if user_id is None else user_id, site_id)).fetchone()
    return r[0] if r else None


@app.route("/auth/site/<site_id>/members")
@require_user
def site_members(site_id):
    if not (_role(site_id) or g.is_admin):
        return jsonify({"status": "error", "reason": "not your camera"}), 403
    rows = db().execute("SELECT u.id, u.name, u.email, gr.role FROM grants gr JOIN users u ON u.id=gr.user_id "
                        "WHERE gr.site_id=? AND u.disabled=0 ORDER BY gr.role='owner' DESC, u.name", (site_id,)).fetchall()
    s_ = sites().get(site_id, {})
    # BOX_SETUP_V2: the owner and the VIGIL admin both get the code (it is the box's setup Wi-Fi password)
    show_code = _role(site_id) == "owner" or g.is_admin
    return jsonify({"status": "ok", "my_role": _role(site_id), "setup_code": s_.get("setup_code", "") if show_code else "",
                    "members": [{"id": r["id"], "name": r["name"] or "", "email": r["email"], "role": r["role"],
                                 "me": r["id"] == g.user_id} for r in rows]})


@app.route("/auth/site/<site_id>/members/<int:uid>/remove", methods=["POST"])
@require_user
def site_member_remove(site_id, uid):
    mine = _role(site_id)
    if uid != g.user_id and mine != "owner" and not g.is_admin:
        return jsonify({"status": "error", "reason": "only the owner can remove people"}), 403
    target = _role(site_id, uid)
    if not target:
        return jsonify({"status": "error", "reason": "not a member"}), 404
    if target == "owner":
        others = db().execute("SELECT COUNT(*) FROM grants WHERE site_id=? AND role='owner' AND user_id<>?",
                              (site_id, uid)).fetchone()[0]
        if not others:
            return jsonify({"status": "error", "reason": "the owner cannot leave; make someone else owner first or delete the account"}), 400
    db().execute("DELETE FROM grants WHERE site_id=? AND user_id=?", (site_id, uid))
    db().commit()
    audit("member_removed:%d" % uid, site_id=site_id)
    return jsonify({"status": "ok"})


@app.route("/auth/site/<site_id>/members/<int:uid>/owner", methods=["POST"])
@require_user
def site_member_make_owner(site_id, uid):
    if _role(site_id) != "owner" and not g.is_admin:
        return jsonify({"status": "error", "reason": "only the owner can do this"}), 403
    if not _role(site_id, uid):
        return jsonify({"status": "error", "reason": "not a member"}), 404
    db().execute("UPDATE grants SET role='owner' WHERE site_id=? AND user_id=?", (site_id, uid))
    db().commit()
    audit("owner_added:%d" % uid, site_id=site_id)
    return jsonify({"status": "ok"})


# SETUP_LIVE_V1: the relay box says how far it got (Wi-Fi, camera found,
# sending), so the app can show real progress while the family sets it up.
_RELAY = {}
try:
    with open(os.path.join(DATA_DIR, "relay_status.json")) as _f:
        _RELAY.update(json.load(_f))
except Exception:
    pass


# BOX_KEY_V1: every box makes a secret of its own the first time it runs (it is in no settings file, on no card and
# in no backup) and sends it with each report. The first one heard for a camera is the only one accepted from then
# on, so a copied settings file or a stream password read off a network cannot speak for that box, change what the
# app shows, collect the home's Wi-Fi passwords or invent a fall. A new memory card: vigilctl.py reset-box.
# Video does not depend on it: a box whose key is refused keeps sending, and falls keep being detected.
_KEY_TOLD = {}


def _same_key(given, want_sha256):
    return bool(given and want_sha256) and hmac.compare_digest(_h(given), want_sha256)


def _box_key_ok(site_id, box):
    """Is this really `box` talking? site_id's stream password was already checked."""
    given = request.headers.get("X-Box-Key", "")
    if box == site_id and len(given) >= 32:
        db().execute("INSERT INTO site_prefs (site_id, key, value) VALUES (?,'box_key',?) ON CONFLICT(site_id, key) "
                     "DO UPDATE SET value=excluded.value WHERE value=''", (box, _h(given)))
        db().commit()
    row = db().execute("SELECT value FROM site_prefs WHERE site_id=? AND key='box_key'", (box,)).fetchone()
    if not row or not row[0]:
        return True                                      # a box from before this: its key is learned once it updates
    if _same_key(given, row[0]):
        return True
    if time.time() - _KEY_TOLD.get(box, 0) > 86400:      # someone holds a copy of this box's settings
        _KEY_TOLD[box] = time.time()
        audit("box_key_refused", site_id=box)
        for to in _admin_emails():
            send_email(to, "VIGIL security: a second device says it is VIGIL-%s" % box,
                       "A device used VIGIL-%s's settings without that box's own key, and was refused.\n\n"
                       "If you just put in a new memory card, run on the cloud server:\n"
                       "  cd ~/VIGIL/cloud && python3 vigilctl.py reset-box %s\n\n"
                       "If the box is missing or you did not expect this, cut it off:\n"
                       "  cd ~/VIGIL/cloud && python3 vigilctl.py lost-box %s\n\n- VIGIL" % (box, box, box))
    return False


def _plain(v, n=80):
    """What a box says is shown in the app and in every admin's email: short text or a sensible number, nothing else."""
    if v is None or isinstance(v, bool):
        return v
    if isinstance(v, (int, float)):
        return v if abs(v) < 1e6 else None               # also refuses NaN and infinity
    return "".join(ch for ch in v if ch.isprintable())[:n] if isinstance(v, str) else None


def _number(v):
    v = _plain(v)
    return v if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def _text(v):
    v = _plain(v)
    return v if isinstance(v, str) else None


def _json_object():
    b = request.get_json(silent=True)
    return b if isinstance(b, dict) else {}


@app.route("/relay/<site_id>/status", methods=["POST"])
def relay_status_post(site_id):
    s_ = sites().get(site_id)
    if not s_ or not _same_key(request.headers.get("X-Relay-Key", ""), s_.get("relay_key_sha256")):
        return jsonify({"status": "error"}), 403
    body = _json_object()
    if not _box_key_ok(site_id, str(body.get("box") or site_id)[:40]):
        return jsonify({"status": "error", "reason": "box_key"}), 403
    rec = {k: _text(body.get(k)) for k in ("state", "camera", "mode", "wifi", "code")}
    rec.update({k: _number(body.get(k)) for k in ("version", "signal_dbm", "temp_c")})   # HEALTH_V1
    rec.update({k: None if body.get(k) is None else body.get(k) is True for k in ("power_low_now", "power_low_since_boot")})
    rec["at"] = time.time()
    # MULTI_CAM_V1: an extra camera is reported by the box that carries it, with that camera's own key
    links = _box_links(strict=True)        # None: could not be read just now, so nothing is changed
    frm = str(body.get("box") or site_id)[:40]
    rec["box"] = frm
    if frm != site_id:
        if links is None:
            return jsonify({"status": "ok"})
        if links.get(site_id) != frm:
            return jsonify({"status": "ok", "stop": True})       # this camera is not on that box any more
        spare = _RELAY_OWN.get(site_id) or {}
        if rec["state"] == "sending":
            _HOST_OK[site_id] = rec["at"]
            if time.time() - _HAND.get(site_id, 0) > 45:
                _HAND.pop(site_id, None)                         # that handover worked: no waiting next time
        elif rec["state"] == "found" and spare.get("state") in ("sending", "found") and time.time() - spare["at"] < 45:
            # HANDOVER_V1: the camera's own box is still sending. Ask it to stop first: two senders knock each
            # other off the video server. If this box then fails to send, the own box keeps it for 10 minutes.
            if time.time() - _HAND.get(site_id, 0) > 600:
                _HAND[site_id] = time.time()
            return jsonify({"status": "ok", "wait": True})
        if rec["state"] != "sending" and spare.get("state") == "sending" and time.time() - spare["at"] < 45:
            return jsonify({"status": "ok"})                     # its own box is sending: that is the true state
        _RELAY[site_id] = rec
        _save_relay()
        return jsonify({"status": "ok"})
    host = (links or {}).get(site_id)
    now_ = _RELAY.get(site_id) or {}
    # its own box is a spare while another box carries it: it sends only while the other one does not
    by_host = bool(host) and now_.get("box") == host
    t = time.time()
    standby = bool(host) and (t - _HOST_OK.get(site_id, 0) < 45 or t - _HAND.get(site_id, 0) < 45
                              or (by_host and now_.get("state") == "sending" and t - now_.get("at", 0) < 45)
                              or (by_host and t - _BOOT < 60))      # VIGIL Cloud itself just restarted
    _RELAY_OWN[site_id] = rec
    if not host or (not standby and (rec["state"] == "sending" or time.time() - now_.get("at", 0) >= 45)):
        _RELAY[site_id] = rec
    ask = _RELAY_CMD.pop(site_id, None)            # OPEN_SETUP_V1: delivered once, with the box's next report
    open_setup = bool(ask and time.time() - ask < 900)
    _save_relay()
    if open_setup:
        audit("box_setup_opened", site_id=site_id)
    loc = _RELAY_LOC.pop(site_id, None)
    locate = bool(loc and time.time() - loc < 120)
    add = [w for w in _RELAY_WIFI.pop(site_id, []) if time.time() - w["at"] < 3600]
    if add:
        audit("box_wifi_sent", site_id=site_id)
    out = {"status": "ok", "open_setup": open_setup, "locate": locate,
           "add_wifi": [{"ssid": w["ssid"], "password": w["password"]} for w in add]}
    if links is not None and _ver(rec) >= MULTI_VERSION:
        out["standby"] = standby
        out["cameras"] = [dict(sites()[c]["stream"], id=c, setup_code=_normalise_code(sites()[c].get("setup_code")))
                          for c in sorted(links) if links[c] == site_id][:MAX_PER_BOX - 1]
    return jsonify(out)


def _save_relay():
    try:                                   # AUTOUPDATE_V1: vigilctl.py boxes reads this
        tmp = os.path.join(DATA_DIR, ".relay_status.%d.tmp" % threading.get_ident())
        with open(tmp, "w") as f:
            json.dump(_RELAY, f)
        os.replace(tmp, os.path.join(DATA_DIR, "relay_status.json"))
    except Exception:
        pass


# MULTI_CAM_V1: one box can carry several cameras. site_prefs "box_of" on a camera names the box
# (the camera id on the box's card) that carries it; nothing there means its own box.
MAX_PER_BOX = 4            # the box's own camera and three more; a Pi 3 has one 2.4 GHz radio
MULTI_VERSION = 3          # boxes report version 3 once they can carry more than one camera
_HOST_OK = {}              # when the shared box last said it is sending this camera
_HAND = {}                 # HANDOVER_V1: when the camera's own box was last asked to make way
_BOOT = time.time()
_RELAY_OWN = {}            # what a camera's own box says while another box carries it


def _ver(r):
    try:
        return int(r.get("version") or 0)
    except (TypeError, ValueError):
        return 0


def _hk(home):
    return " ".join((home or "").lower().split())


def _has_box(s_):
    return not (s_.get("remote") or s_.get("no_box"))


def _box_links(strict=False):
    """{camera: box} for every choice that still holds: both exist, and one person owns both.
    strict: None when the choices could not be read, so a busy database never reads as "no cameras"."""
    all_ = sites()
    out = {}
    try:
        rows = db().execute("SELECT site_id, value FROM site_prefs WHERE key='box_of'").fetchall()
        by_admin = {r[0] for r in db().execute("SELECT site_id FROM site_prefs WHERE key='box_admin' AND value='1'")}
    except sqlite3.Error:
        return None if strict else {}
    for cam, box in rows:
        if box and box != cam and cam in all_ and box in all_ and all_[cam].get("stream") and _has_box(all_[box]):
            if cam in by_admin or db().execute("SELECT 1 FROM grants a JOIN grants b ON a.user_id=b.user_id WHERE a.site_id=? AND "
                            "b.site_id=? AND a.role='owner' AND b.role='owner'", (cam, box)).fetchone():
                out[cam] = box
    return out


def _box_for(site_id):
    """The box that a camera's commands (find it, new Wi-Fi, open setup) go to."""
    return _box_links().get(site_id, site_id)


def _box_seen(box):
    """The newest report from a box itself, for its own camera or for one it carries."""
    seen = [r for r in list(_RELAY.values()) + list(_RELAY_OWN.values()) if r.get("box") == box]
    own = _RELAY.get(box) or {}
    if not own.get("box"):                 # saved by an older gateway
        seen.append(own)
    return max(seen, key=lambda r: r.get("at") or 0, default={})


def _box_online(box):
    r = _box_seen(box)
    return bool(r.get("at")) and time.time() - r["at"] < 45


def _box_choices(site_id):
    """Boxes this camera could use: the signed-in person's own, with room for one more."""
    links = _box_links()
    mine = _role(site_id) == "owner"
    if not (mine or g.is_admin):
        return []
    home = _hk(public_site(sites()[site_id])["home"])
    out = []
    for s_ in user_sites(g.user_id, g.is_admin):
        b = s_["id"]
        if b == site_id or not _has_box(s_) or b in links:
            continue
        if not (mine and _role(b) == "owner") and not (g.is_admin and home and _hk(public_site(s_)["home"]) == home):
            continue
        r = _box_seen(b)
        n = 1 + sum(1 for v in links.values() if v == b)
        ready = _ver(r) >= MULTI_VERSION
        here = links.get(site_id) == b
        why = "" if here else "It already has %d cameras." % n if n >= MAX_PER_BOX else \
            "It is not online." if not _box_online(b) else \
            "It is still updating itself. Try again in 15 minutes." if not ready else ""
        p = public_site(s_)
        out.append({"box": b, "name": p["name"], "home": p["home"], "cameras": n, "online": _box_online(b),
                    "wifi": r.get("wifi"), "signal_dbm": r.get("signal_dbm"), "in_use": here, "ok": not why, "why": why})
    return out


@app.route("/auth/site/<site_id>/relay/box", methods=["POST"])
@require_user
def relay_choose_box(site_id):
    """MULTI_CAM_V1: this camera uses a box that is already in the home ("" = its own box again)."""
    s_ = sites().get(site_id)
    if not s_ or not (_role(site_id) == "owner" or g.is_admin):
        return jsonify({"status": "error", "reason": "only the owner can change the box"}), 403
    box = str((request.get_json(silent=True) or {}).get("box") or "").strip()
    if box == site_id:
        box = ""
    if box:
        if not _has_box(s_):
            return jsonify({"status": "error", "reason": "This camera runs on its own computer and does not use a box."}), 409
        if not s_.get("stream"):
            return jsonify({"status": "error", "reason": "VIGIL Cloud is still updating. Try again in a few minutes."}), 409
        ch = next((c for c in _box_choices(site_id) if c["box"] == box), None)
        if not ch:
            return jsonify({"status": "error", "reason": "That box cannot be used for this camera."}), 403
        if not ch["ok"]:
            return jsonify({"status": "error", "reason": ch["why"]}), 409
        if site_id in _box_links().values():
            return jsonify({"status": "error", "reason": "This camera's own box carries other cameras. Move those first."}), 409
        own = _RELAY_OWN.get(site_id) or _RELAY.get(site_id) or {}
        if own.get("box", site_id) == site_id and time.time() - (own.get("at") or 0) < 45 and _ver(own) < MULTI_VERSION:
            return jsonify({"status": "error", "reason": "This camera's own box is still updating itself. Try again in 15 minutes."}), 409
        # a camera without a home yet joins the box's home
        nm, hm = _site_names().get(site_id, (None, None))
        there = public_site(sites()[box])["home"]
        if not (hm if hm is not None else s_.get("home", "")) and there:
            db().execute("INSERT OR REPLACE INTO site_names (site_id, name, home) VALUES (?,?,?)", (site_id, nm, there))
            db().commit()
    _set_pref(site_id, "box_admin", "1" if box and not (_role(site_id) == "owner" and _role(box) == "owner") else "")
    _HOST_OK.pop(site_id, None)
    _HAND.pop(site_id, None)
    _set_pref(site_id, "box_of", box)
    audit("box_shared:%s" % box if box else "box_own", site_id=site_id)
    return jsonify({"status": "ok", "box": box or site_id})


MAX_SENSORS = 12
_SENSOR_IDS = {}
_RELAY_CMD = {}
_RELAY_WIFI = {}     # WIFI_FROM_APP_V1: {site: [{"ssid", "password", "at"}]}, held in memory only
_RELAY_LOC = {}


@app.route("/auth/site/<site_id>/relay/locate", methods=["POST"])
@require_user
def relay_locate(site_id):
    """LOCATE_V1: "Find this box": its light flashes three times quickly, over and over, for a minute,
    so the family can tell which box belongs to which camera."""
    if not (_role(site_id) or g.is_admin):
        return jsonify({"status": "error"}), 403
    if not _has_box(sites().get(site_id) or {}):          # SETUP_NOBOX_V1
        return jsonify({"status": "error", "reason": "This camera runs on its own computer and has no VIGIL box."}), 409
    box = _box_for(site_id)
    online = _box_online(box)
    _RELAY_LOC[box] = time.time()
    return jsonify({"status": "ok", "box_online": online})


@app.route("/auth/site/<site_id>/relay/wifi", methods=["POST"])
@require_user
def relay_add_wifi(site_id):
    """WIFI_FROM_APP_V1: save a Wi-Fi on a box that is online, from the app, without joining the box's
    setup Wi-Fi: the next home's Wi-Fi before it travels, or a hospital's new password before the old
    one stops working. Delivered with the box's next report (within about 10 s); never stored on disk."""
    if not (_role(site_id) == "owner" or g.is_admin):
        return jsonify({"status": "error", "reason": "only the owner can change the box"}), 403
    if not _has_box(sites().get(site_id) or {}):          # SETUP_NOBOX_V1
        return jsonify({"status": "error", "reason": "This camera runs on its own computer and has no VIGIL box."}), 409
    box = _box_for(site_id)
    b = request.get_json(silent=True) or {}
    ssid = str(b.get("ssid") or "").strip()
    pw = str(b.get("password") or "")
    if not ssid or len(ssid) > 32 or (pw and not 8 <= len(pw) <= 63):
        return jsonify({"status": "error", "reason": "Check the Wi-Fi name, and that the password has 8 to 63 characters."}), 400
    online = _box_online(box)
    if not online:
        return jsonify({"status": "error", "reason": "The box is not online right now, so it cannot be sent there. Use Set up the box instead."}), 409
    q = [w for w in _RELAY_WIFI.get(box, []) if w["ssid"] != ssid]
    _RELAY_WIFI[box] = q + [{"ssid": ssid, "password": pw, "at": time.time()}]
    audit("box_wifi_queued", site_id=site_id)
    return jsonify({"status": "ok"})


@app.route("/auth/site/<site_id>/relay/open-setup", methods=["POST"])
@require_user
def relay_open_setup(site_id):
    """OPEN_SETUP_V1: "Change Wi-Fi" or "New camera" in the app for a box that is online: the box
    opens its setup Wi-Fi (VIGIL-<camera id>) within about 10 seconds, for 15 minutes."""
    if not (_role(site_id) == "owner" or g.is_admin):
        return jsonify({"status": "error", "reason": "only the owner can change the box"}), 403
    if not _has_box(sites().get(site_id) or {}):          # SETUP_NOBOX_V1
        return jsonify({"status": "error", "reason": "This camera runs on its own computer and has no VIGIL box."}), 409
    box = _box_for(site_id)
    online = _box_online(box)
    _RELAY_CMD[box] = time.time()
    return jsonify({"status": "ok", "box_online": online})


@app.route("/relay/<site_id>/sensor", methods=["POST"])
def relay_sensor_post(site_id):
    """SENSOR_V1: a sensor in the home (the bathroom radar) reports through VIGIL Cloud with the
    home box's key; the gateway passes it to that camera's server, which decides on alerts."""
    s_ = sites().get(site_id)
    key = request.headers.get("X-Relay-Key", "")
    if not s_:
        return jsonify({"status": "error"}), 403
    # SENSOR_KEY_V1: a sensor on its own board has its own key (vigilctl.py sensor); one on a VIGIL box proves that box
    if not _same_key(key, s_.get("sensor_key_sha256")):
        if not _same_key(key, s_.get("relay_key_sha256")):
            return jsonify({"status": "error"}), 403
        if not _box_key_ok(site_id, site_id):
            return jsonify({"status": "error", "reason": "box_key"}), 403
    body = _json_object()
    ev = {k: _plain(body.get(k), 40) for k in ("sensor_id", "room", "kind", "event", "at") if isinstance(body.get(k), str)}
    # a taken-over sensor cannot fill the home's list with made-up ones; the ones already known always get through
    ids = _SENSOR_IDS.setdefault(site_id, set())
    if ev.get("sensor_id") and ev["sensor_id"] not in ids:
        ids.update(x["id"] for x in _SENSORS.get(site_id, []))
        if len(ids) >= MAX_SENSORS and ev["sensor_id"] not in ids:
            return jsonify({"status": "error", "reason": "too many sensors on this camera"}), 429
        ids.add(ev["sensor_id"])
    try:
        r = requests.post(s_["internal_url"].rstrip("/") + "/sensor/event", json=ev,
                          headers={"X-VIGIL-Key": s_["api_key"]}, timeout=10)
        return Response(r.content, status=r.status_code, content_type="application/json")
    except requests.RequestException:
        return jsonify({"status": "error", "reason": "this camera's server is not responding"}), 502


@app.route("/auth/site/<site_id>/settings", methods=["POST"])
@require_user
def site_settings(site_id):
    """SITE_NAMES_V1: an owner renames a camera, or puts it in a home with others."""
    if not (_role(site_id) == "owner" or g.is_admin):
        return jsonify({"status": "error", "reason": "only the owner can change this"}), 403
    body = request.get_json(silent=True) or {}
    cur = _site_names().get(site_id, (None, None))
    name = body["name"].strip()[:40] if isinstance(body.get("name"), str) else cur[0]
    home = body["home"].strip()[:40] if isinstance(body.get("home"), str) else cur[1]
    if name is not None and not name:
        return jsonify({"status": "error", "reason": "type a name"}), 400
    db().execute("INSERT OR REPLACE INTO site_names (site_id, name, home) VALUES (?,?,?)", (site_id, name, home))
    db().commit()
    if isinstance(body.get("video_locked"), bool):                     # PRIVACY_LOCK_V1
        _set_pref(site_id, "video_locked", "1" if body["video_locked"] else "0")
        audit("video_locked" if body["video_locked"] else "video_unlocked", site_id=site_id)
    if isinstance(body.get("consent"), dict):                           # CONSENT_V1
        who = str(body["consent"].get("who") or "").strip()[:120]
        if body["consent"].get("clear"):
            for k in ("consent_at", "consent_who", "consent_notice"):
                _set_pref(site_id, k, "")
            audit("consent_cleared", site_id=site_id)
        elif not who:
            return jsonify({"status": "error", "reason": "write who agreed, for example: Grandpa himself"}), 400
        else:
            _set_pref(site_id, "consent_who", who)
            _set_pref(site_id, "consent_notice", "1" if body["consent"].get("notice") else "0")
            _set_pref(site_id, "consent_at", time.strftime("%Y-%m-%d", time.gmtime()))
            audit("consent_recorded", site_id=site_id)
    if "name" in body or "home" in body:
        audit("rename", site_id=site_id)
    if "home" in body and home and os.environ.get("VIGIL_WATCHDOG", "1") == "1":
        # HOMES_V1: a camera put into a home learns its people now, not at the next pass
        grp = _home_groups().get(site_id, [site_id])
        threading.Thread(target=lambda: _sync_home(grp), daemon=True).start()
    return jsonify({"status": "ok", "site": public_site(sites()[site_id]),
                    "sites": [public_site(x) for x in user_sites(g.user_id, g.is_admin)]})


_COPY_KEYS = ("is_resident", "height_cm", "birth_year", "sex", "weight_kg", "emergency_name", "emergency_phone",
              "relationship")


def _copy_person(p, b):
    """COPY_PEOPLE_V1 / HOMES_V1: add one person (who they are, details, photo, consent) to camera b.
    Returns (200, new person id), (409, None) when someone of that name is already there, or (code, why)."""
    name = (p.get("name") or "").strip()
    body = {k: p.get(k) for k in _COPY_KEYS if p.get(k) is not None}
    body["name"] = name
    ph = p.get("photo_b64")
    if ph and len(ph) <= 200 * 1024:
        body["photo_b64"] = ph
    try:
        url_new = "%s/persons/new" % b["internal_url"].rstrip("/")
        hdr = {"X-VIGIL-Key": b["api_key"]}
        r = requests.post(url_new, json=body, headers=hdr, timeout=20)
        if r.status_code == 400:
            # COPY_PEOPLE_V2: one detail the new camera will not take (an old phone format, a height
            # outside its range) used to drop the whole person without saying so. Copy who they
            # are and their photo; the details can be added there.
            minimal = {k: body[k] for k in ("name", "is_resident", "photo_b64") if k in body}
            r = requests.post(url_new, json=minimal, headers=hdr, timeout=20)
    except Exception as e:
        return 0, "the camera did not answer (%s)" % type(e).__name__
    if r.status_code == 409:
        return 409, None
    if r.status_code != 200:
        try:
            why = r.json().get("reason") or "error %d" % r.status_code
        except Exception:
            why = "error %d" % r.status_code
        return r.status_code, why
    pid = None
    try:
        pid = r.json().get("person_id")
    except Exception:
        pass
    if pid and p.get("consent_at"):
        try:
            requests.post("%s/persons/%s/consent" % (b["internal_url"].rstrip("/"), pid),
                          json={"given": True, "by": p.get("consent_by") or "", "at": p.get("consent_at")},
                          headers={"X-VIGIL-Key": b["api_key"]}, timeout=20)
        except Exception:
            pass
    return 200, pid


@app.route("/auth/site/<site_id>/copy-people", methods=["POST"])
@require_user
def copy_people(site_id):
    """COPY_PEOPLE_V1: the same family on two cameras. Copies each person (name,
    who lives there, height, details, photo) from another camera this owner has;
    the photo teaches the new camera their face. People already there are kept."""
    body_in = request.get_json(silent=True) or {}
    src = body_in.get("from")
    only = {str(n).strip().lower() for n in (body_in.get("names") or [])}   # COPY_PEOPLE_V2: chosen people only
    if not (_role(site_id) == "owner" or g.is_admin) or not (_role(src) == "owner" or g.is_admin):
        return jsonify({"status": "error", "reason": "you need to own both cameras"}), 403
    a, b = sites().get(src), sites().get(site_id)
    if not a or not b or src == site_id:
        return jsonify({"status": "error", "reason": "choose another camera"}), 400
    try:
        people = requests.get("%s/persons" % a["internal_url"].rstrip("/"), headers={"X-VIGIL-Key": a["api_key"]},
                              timeout=20).json()
    except Exception:
        return jsonify({"status": "error", "reason": "the other camera's server is not responding"}), 502
    added, skipped, failed = [], [], []
    for p in people if isinstance(people, list) else []:
        name = (p.get("name") or "").strip()
        if not name:
            continue                                         # unnamed visitors stay where they were seen
        if only and name.lower() not in only:
            continue
        code, info = _copy_person(p, b)
        if code == 200:
            added.append(name)
        elif code == 409:
            skipped.append(name)
        else:
            failed.append({"name": name, "reason": info})
    audit("copy people from %s" % src, site_id=site_id)
    return jsonify({"status": "ok", "added": added, "already_there": skipped, "failed": failed})


# HOMES_V1: cameras in one home are one home. A home is the cameras that share a home name and an
# owner (two families who both say "Home" are never joined). Everyone named on any camera in a home
# is added to every camera in it, a rename follows, and someone removed from one room on purpose is
# not put back. Alerts and people come back as one list for the home, each saying which room.
_HOME_LOCK = threading.Lock()


def _home_name(sid, _names=None, _sites=None):
    nm = (_names if _names is not None else _site_names()).get(sid, (None, None))
    s = (_sites if _sites is not None else sites()).get(sid, {})
    return (nm[1] if nm[1] is not None else s.get("home", "")) or ""


def _room_name(sid, _names=None, _sites=None):
    nm = (_names if _names is not None else _site_names()).get(sid, (None, None))
    s = (_sites if _sites is not None else sites()).get(sid, {})
    return nm[0] or s.get("name") or sid


def _home_groups():
    """{site_id: sorted site ids of its home}. A camera with no home name is a home of its own."""
    all_s, names = sites(), _site_names()
    key = {sid: " ".join(_home_name(sid, names, all_s).lower().split()) for sid in all_s}
    c = sqlite3.connect(DB_PATH, timeout=10)
    owners = {}
    for uid, sid in c.execute("SELECT user_id, site_id FROM grants WHERE role='owner'"):
        owners.setdefault(sid, set()).add(uid)
    c.close()
    parent = {sid: sid for sid in all_s}

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x
    first = {}
    for sid in sorted(all_s):
        if not key[sid]:
            continue
        for who in (owners.get(sid) or {None}):
            k = (who, key[sid])
            if k in first:
                parent[find(sid)] = find(first[k])
            else:
                first[k] = sid
    out = {}
    for sid in all_s:
        out.setdefault(find(sid), []).append(sid)
    return {sid: sorted(out[find(sid)]) for sid in all_s}


def _my_home(site_id):
    """The cameras of site_id's home that the signed-in person was given (admins: all of them)."""
    grp = _home_groups().get(site_id, [site_id])
    return [x for x in grp if g.is_admin or _role(x)]


def _ask_sites(ids, path, timeout=8):
    """{site_id: json or None} for several cameras at once."""
    all_s, out = sites(), {}

    def one(sid):
        s_ = all_s.get(sid)
        try:
            r = requests.get(s_["internal_url"].rstrip("/") + path, headers={"X-VIGIL-Key": s_["api_key"]},
                             timeout=timeout)
            out[sid] = r.json() if r.ok else None
        except Exception:
            out[sid] = None
    ts = [threading.Thread(target=one, args=(sid,), daemon=True) for sid in ids if sid in all_s]
    for t in ts:
        t.start()
    for t in ts:
        t.join(timeout + 2)
    return {sid: out.get(sid) for sid in ids}


# HOME_SYNC_V2: one person, one record. Copying only the people a camera was missing left someone already on
# two cameras with two photos and two sets of details. Now each field has one value for the home. The gateway
# keeps only fingerprints (hashes) of the values, never the values: a camera whose value differs from what it
# held at the last pass is where someone changed it, and that change goes to the other rooms.
_DETAILS = ("birth_year", "sex", "weight_kg", "emergency_name", "emergency_phone", "relationship")
_SYNC_FIELDS = ("photo", "height_cm", "resident", "consent", "away") + _DETAILS


def _field(p, f):
    if f == "photo":
        return p.get("photo_b64") or ""
    if f == "resident":
        return bool(p.get("is_resident"))
    if f == "consent":
        return (p.get("consent_by") or "") if p.get("consent_at") else None
    if f == "away":
        return bool(p.get("away"))
    v = p.get(f)
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else (v or None)


def _fh(v):
    return hashlib.sha256(json.dumps(v).encode()).hexdigest()[:24]


def _set_field(site, pid, f, p):
    """Give one camera's record of a person the value that p holds. True when the camera took it."""
    v = _field(p, f)
    if f == "photo":
        path, body = "photo/set" if v else "photo/clear", {"photo_b64": v} if v else {}
    elif f == "resident":
        path, body = "identify", {"name": (p.get("name") or "").strip(), "is_resident": v}
    elif f == "consent":
        path, body = "consent", {"given": False} if v is None else {"given": True, "by": v, "at": p.get("consent_at")}
    elif f == "away":
        path, body = "away", {"away": v}
    elif f == "height_cm":
        path, body = "height", {"height_cm": v}
    else:
        path, body = "details", {f: "" if v is None else p.get(f)}
    try:
        return requests.post("%s/persons/%s/%s" % (site["internal_url"].rstrip("/"), pid, path), json=body,
                             headers={"X-VIGIL-Key": site["api_key"]}, timeout=20).status_code == 200
    except Exception:
        return False


def _sync_profiles(c, members, people, ids):
    """members: {key: [(site, person id)]}; people: what each answering camera holds now."""
    all_s = sites()
    seen = {(r[0], r[1], r[2]): r[3] for r in c.execute(
        "SELECT site_id, person_id, field, h FROM home_seen WHERE site_id IN (%s)" % ",".join("?" * len(ids)), ids)}
    for k, ms in members.items():
        live = [m for m in ms if m[0] in people and m[1] in people[m[0]]]
        if not live:
            continue
        value = dict(c.execute("SELECT field, h FROM home_value WHERE key=?", (k,)).fetchall())
        rec = {m: people[m[0]][m[1]] for m in live}
        for f in _SYNC_FIELDS:
            now = {m: _fh(_field(rec[m], f)) for m in live}
            usable = live
            changed = [m for m in usable if seen.get(m + (f,)) not in (None, now[m])]
            holders = [m for m in usable if now[m] == value.get(f)]
            if changed:
                win = changed[0]
            elif holders:
                win = holders[0]
            elif value.get(f) and len(live) < len(ms):
                win = None                                       # the room that has it is not answering: wait
            else:                                                # first time: the fullest answer
                order = sorted(usable, key=lambda m: str(rec[m].get("last_seen_at") or ""), reverse=True)
                if f == "photo":
                    order.sort(key=lambda m: -len(_field(rec[m], f)))       # the clearest picture
                else:
                    order.sort(key=lambda m: _field(rec[m], f) in (None, False, ""))
                win = order[0] if order else None
            for m in live:
                if win and m != win and now[m] != now[win] and _set_field(all_s[m[0]], m[1], f, rec[win]):
                    now[m] = now[win]
                c.execute("INSERT OR REPLACE INTO home_seen (site_id, person_id, field, h) VALUES (?,?,?,?)", m + (f, now[m]))
            if win:
                c.execute("INSERT OR REPLACE INTO home_value (key, field, h) VALUES (?,?,?)", (k, f, now[win]))


def _sync_faces(c, members, live):
    """Face views each camera has confirmed, offered to the home's other cameras. Sent again only when they change."""
    all_s = sites()
    got = {sid: d for sid, d in _ask_sites(live, "/identity/faces", timeout=20).items()
           if isinstance(d, dict) and isinstance(d.get("people"), dict)}
    for ms in members.values():
        for sid, pid in ms:
            v = got.get(sid, {}).get("people", {}).get(pid)
            if not v:
                continue
            h = _fh([got[sid].get("model"), v.get("b64")])
            for tsid, tpid in ms:
                if tsid == sid or tsid not in got or got[tsid].get("model") != got[sid].get("model"):
                    continue
                f = "faces<%s/%s" % (sid, pid)
                if c.execute("SELECT 1 FROM home_seen WHERE site_id=? AND person_id=? AND field=? AND h=?",
                             (tsid, tpid, f, h)).fetchone():
                    continue
                try:
                    r = requests.post("%s/persons/%s/faces" % (all_s[tsid]["internal_url"].rstrip("/"), tpid),
                                      json={"model": got[sid].get("model"), "dim": v.get("dim"), "b64": v.get("b64")},
                                      headers={"X-VIGIL-Key": all_s[tsid]["api_key"]}, timeout=20)
                    if r.status_code == 200:
                        c.execute("INSERT OR REPLACE INTO home_seen (site_id, person_id, field, h) VALUES (?,?,?,?)",
                                  (tsid, tpid, f, h))
                except Exception:
                    pass


def _sync_home(ids):
    """Make every answering camera in one home know the same named people. Returns rooms skipped."""
    if len(ids) < 2:
        return []
    all_s, names = sites(), _site_names()
    with _HOME_LOCK:
        # read inside the lock: a list read before another pass finished would make the people that
        # pass just added look as if someone had removed them
        got = _ask_sites(ids, "/persons", timeout=20)
        live = [sid for sid in ids if isinstance(got.get(sid), list)]
        skipped = [_room_name(sid, names, all_s) for sid in ids if sid not in live]
        c = sqlite3.connect(DB_PATH, timeout=10)
        link = {(r[0], r[1]): [r[2], r[3]] for r in c.execute(
            "SELECT site_id, person_id, key, name FROM home_links WHERE site_id IN (%s)" % ",".join("?" * len(ids)), ids)}
        people = {sid: {str(p["id"]): p for p in got[sid] if (p.get("name") or "").strip()} for sid in live}

        def nm(p):
            return (p.get("name") or "").strip()
        # 1. a name changed on one camera since the last pass follows to the others
        for sid in live:
            for pid, p in people[sid].items():
                lk = link.get((sid, pid))
                if not lk or lk[1] == nm(p):
                    continue
                old, new = lk[1], nm(p)
                for (osid, opid), olk in link.items():
                    if olk[0] != lk[0] or (osid, opid) == (sid, pid) or osid not in people:
                        continue
                    op = people[osid].get(opid)
                    if op and nm(op) == old:
                        s_ = all_s[osid]
                        try:
                            r = requests.post("%s/persons/%s/identify" % (s_["internal_url"].rstrip("/"), opid),
                                              json={"name": new, "is_resident": bool(op.get("is_resident"))},
                                              headers={"X-VIGIL-Key": s_["api_key"]}, timeout=20)
                            if r.status_code == 200:
                                op["name"] = new
                                olk[1] = new
                        except Exception:
                            pass
                lk[1] = new
        # 2. someone removed from a camera that answered stays removed there
        for (sid, pid), lk in list(link.items()):
            if sid in people and pid not in people[sid]:
                # merging two entries of one person removes an entry, not the person; and a camera whose
                # whole list is empty was reset or replaced, not emptied by hand one person at a time
                still = any(o != pid and (link.get((sid, o)) or [None, ""])[0] == lk[0] or
                            nm(q).lower() == lk[1].lower() for o, q in people[sid].items())
                if people[sid] and not still:
                    c.execute("INSERT OR IGNORE INTO home_gone (key, site_id) VALUES (?,?)", (lk[0], sid))
                c.execute("DELETE FROM home_links WHERE site_id=? AND person_id=?", (sid, pid))
                del link[(sid, pid)]
        # 3. everyone named gets one home-wide key (the same name on two cameras is the same person)
        for sid in live:
            for pid, p in people[sid].items():
                if (sid, pid) in link:
                    continue
                k = next((lk[0] for (osid, opid), lk in link.items()
                          if lk[1].lower() == nm(p).lower() and osid in ids), None) or secrets.token_hex(8)
                link[(sid, pid)] = [k, nm(p)]
                c.execute("DELETE FROM home_gone WHERE key=? AND site_id=?", (k, sid))   # added back by hand
        # 4. each camera that is missing someone gets them, photo and all
        gone = {(r[0], r[1]) for r in c.execute("SELECT key, site_id FROM home_gone")}
        members, copied = {}, set()
        for (sid, pid), lk in link.items():
            members.setdefault(lk[0], []).append((sid, pid))
        for k, ms in members.items():
            have = {sid for sid, _ in ms}
            src = [people[sid][pid] for sid, pid in ms if sid in people and pid in people[sid]]
            if not src:
                continue
            src.sort(key=lambda p: str(p.get("last_seen_at") or ""), reverse=True)     # newest first,
            src.sort(key=lambda p: not p.get("photo_b64"))                             # with a photo before without
            for t in live:
                if t in have or (k, t) in gone:
                    continue
                if any(nm(q).lower() == nm(src[0]).lower() for q in people[t].values()):
                    continue
                code, pid = _copy_person(src[0], all_s[t])
                if code == 200 and pid:
                    link[(t, str(pid))] = [k, nm(src[0])]
                    copied.add(k)
        for (sid, pid), lk in link.items():
            c.execute("INSERT OR REPLACE INTO home_links (site_id, person_id, key, name) VALUES (?,?,?,?)",
                      (sid, pid, lk[0], lk[1]))
        # 5. one photo, one set of details, and the same confirmed faces in every room (HOME_SYNC_V2)
        if copied:                                               # read back the records just made
            for sid, ps in _ask_sites(live, "/persons", timeout=20).items():
                if isinstance(ps, list):
                    people[sid] = {str(p["id"]): p for p in ps if nm(p)}
        members = {}
        for (sid, pid), lk in link.items():
            members.setdefault(lk[0], []).append((sid, pid))
        _sync_profiles(c, members, people, ids)
        _sync_faces(c, members, live)
        c.execute("DELETE FROM home_seen WHERE NOT EXISTS (SELECT 1 FROM home_links l WHERE l.site_id=home_seen.site_id "
                  "AND l.person_id=home_seen.person_id)")
        c.execute("DELETE FROM home_value WHERE key NOT IN (SELECT key FROM home_links)")
        c.commit()
        c.close()
    return skipped


def sync_all_homes():
    done = set()
    for sid, grp in _home_groups().items():
        if len(grp) > 1 and tuple(grp) not in done:
            done.add(tuple(grp))
            try:
                _sync_home(grp)
            except Exception as e:
                print("[HOMES] sync %s failed: %s" % (",".join(grp), e), flush=True)


def home_sync_loop():
    while True:
        time.sleep(300)
        sync_all_homes()


@app.route("/auth/home/<site_id>/sync", methods=["POST"])
@require_user
def home_sync(site_id):
    if not (_role(site_id) == "owner" or g.is_admin):
        return jsonify({"status": "error", "reason": "only the owner can do this"}), 403
    grp = [x for x in _home_groups().get(site_id, [site_id]) if g.is_admin or _role(x) == "owner"]
    skipped = _sync_home(grp)
    audit("home sync", site_id=site_id)
    return jsonify({"status": "ok", "rooms": len(grp), "skipped": skipped})


@app.route("/auth/home/<site_id>/alerts")
@require_user
def home_alerts(site_id):
    if not (_role(site_id) or g.is_admin):
        return jsonify({"status": "error", "reason": "not your camera"}), 403
    ids, names, all_s = _my_home(site_id), _site_names(), sites()
    got = _ask_sites(ids, "/alerts/all", timeout=4)      # one stuck room must not hold back a fall in another
    out = []
    for sid in ids:
        for a in got.get(sid) or []:
            if isinstance(a, dict):
                out.append(dict(a, site_id=sid, room=_room_name(sid, names, all_s), key="%s:%s" % (sid, a.get("id"))))
    out.sort(key=lambda a: str(a.get("detected_at") or ""), reverse=True)
    rooms = [{"id": sid, "name": _room_name(sid, names, all_s), "online": _STATUS.get(sid, {}).get("online"),
              "ok": isinstance(got.get(sid), list)} for sid in ids]
    return jsonify({"status": "ok", "home": _home_name(site_id, names, all_s), "rooms": rooms, "alerts": out})


@app.route("/auth/home/<site_id>/people")
@require_user
def home_people(site_id):
    if not (_role(site_id) or g.is_admin):
        return jsonify({"status": "error", "reason": "not your camera"}), 403
    ids, names, all_s = _my_home(site_id), _site_names(), sites()
    got = _ask_sites(ids, "/persons")
    merged, visitors = {}, []
    for sid in ids:
        room, unnamed = _room_name(sid, names, all_s), 0
        for p in got.get(sid) or []:
            name = (p.get("name") or "").strip()
            if not name:
                unnamed += 1
                continue
            m = merged.setdefault(name.lower(), {"name": name, "is_resident": False, "last_seen_at": None,
                                                 "last_room": None, "last_site_id": None, "rooms": []})
            seen = p.get("last_seen_at")
            if str(p.get("id") or "").startswith("named_") and seen == p.get("first_seen_at"):
                seen = None      # added by hand or copied here, and never yet seen by this camera
            m["is_resident"] = m["is_resident"] or bool(p.get("is_resident"))
            m["rooms"].append({"site_id": sid, "room": room, "person_id": p.get("id"), "last_seen_at": seen,
                               "away": bool(p.get("away"))})
            if seen and str(seen) > str(m["last_seen_at"] or ""):
                m["last_seen_at"], m["last_room"], m["last_site_id"] = seen, room, sid
        if unnamed:
            visitors.append({"site_id": sid, "room": room, "count": unnamed})
    people = sorted(merged.values(), key=lambda m: (not m["is_resident"], m["name"].lower()))
    return jsonify({"status": "ok", "home": _home_name(site_id, names, all_s), "people": people, "visitors": visitors})


@app.route("/auth/home/<site_id>/today")
@require_user
def home_person_today(site_id):
    """HOME_SYNC_V2: one person's day over every room. Minutes add up; walking numbers come from the room with
    the most readings, because two cameras measure speed slightly differently and an average would mean neither."""
    if not (_role(site_id) or g.is_admin):
        return jsonify({"status": "error", "reason": "not your camera"}), 403
    want = " ".join(str(request.args.get("name") or "").lower().split())
    ids, names, all_s = _my_home(site_id), _site_names(), sites()
    people = _ask_sites(ids, "/persons")
    days = []
    for sid in ids:
        for p in people.get(sid) or []:
            if want and " ".join((p.get("name") or "").lower().split()) == want:
                d = _ask_sites([sid], "/persons/%s/today" % p["id"]).get(sid)
                if isinstance(d, dict) and "active_minutes" in d:
                    days.append((sid, d))
    if not days:
        return jsonify({"status": "error", "reason": "nobody of that name here"}), 404
    best = max(days, key=lambda x: (x[1].get("camera_data_points") or 0, x[0] == site_id))
    act = sum(d.get("active_minutes") or 0 for _, d in days)
    still = sum(d.get("still_minutes") or 0 for _, d in days)
    out = dict(best[1], active_minutes=round(act, 1), still_minutes=round(still, 1),
               activity_level_pct=round(100.0 * act / (act + still), 1) if act + still > 0 else None,
               walk_room=_room_name(best[0], names, all_s) if best[1].get("camera_data_points") else None,
               rooms=[{"room": _room_name(sid, names, all_s), "active_minutes": d.get("active_minutes"),
                       "still_minutes": d.get("still_minutes")} for sid, d in days],
               silent=[_room_name(sid, names, all_s) for sid in ids if not isinstance(people.get(sid), list)])
    return jsonify(out)


@app.route("/auth/home/<site_id>/rename", methods=["POST"])
@require_user
def home_rename(site_id):
    if not (_role(site_id) == "owner" or g.is_admin):
        return jsonify({"status": "error", "reason": "only the owner can change this"}), 403
    to = str((request.get_json(silent=True) or {}).get("to") or "").strip()[:40]
    if not to:
        return jsonify({"status": "error", "reason": "type a name for the home"}), 400
    names = _site_names()
    for sid in _home_groups().get(site_id, [site_id]):
        if g.is_admin or _role(sid) == "owner":
            db().execute("INSERT OR REPLACE INTO site_names (site_id, name, home) VALUES (?,?,?)",
                         (sid, names.get(sid, (None, None))[0], to))
    db().commit()
    audit("home rename", site_id=site_id)
    return jsonify({"status": "ok", "sites": [public_site(x) for x in user_sites(g.user_id, g.is_admin)]})


@app.route("/auth/site/<site_id>/relay")
@require_user
def relay_status_get(site_id):
    if not (_role(site_id) or g.is_admin):
        return jsonify({"status": "error", "reason": "not your camera"}), 403
    r = dict(_RELAY.get(site_id) or {})
    st = _STATUS.get(site_id, {})
    if not _has_box(sites().get(site_id) or {}):          # SETUP_NOBOX_V1: nothing to set up, say so
        return jsonify({"status": "ok", "no_box": True, "box_online": False, "site_online": bool(st.get("online"))})
    box = _box_for(site_id)                               # MULTI_CAM_V1
    if box != site_id and r.get("box") != box and r.get("state") != "sending":
        r = {k: v for k, v in _box_seen(box).items() if k not in ("state", "camera", "mode")}   # not reported on yet
    age = time.time() - r["at"] if r.get("at") else None
    return jsonify({"status": "ok", "box_online": _box_online(box), "box_age_s": age,
                    "box": box, "own_box": box == site_id, "boxes": _box_choices(site_id),
                    "on_box": sorted([box] + [c for c, v in _box_links().items() if v == box]),
                    "box_wifi_name": "VIGIL-%s" % box, "setup_requested": box in _RELAY_CMD,
                    "state": r.get("state"), "camera": r.get("camera"), "wifi": r.get("wifi"),
                    "signal_dbm": r.get("signal_dbm"), "code": r.get("code"),
                    "power_low": bool(r.get("power_low_now") or r.get("power_low_since_boot")), "temp_c": r.get("temp_c"),
                    "site_online": bool(st.get("online"))})


# ACCOUNT_DELETE_V1 (App Store 5.1.1(v)): delete the account from inside the app.
@app.route("/auth/delete", methods=["POST"])
@require_user
def delete_account():
    body = request.get_json(silent=True) or {}
    u = db().execute("SELECT * FROM users WHERE id=?", (g.user_id,)).fetchone()
    if not check_password_hash(u["pw_hash"], body.get("password") or ""):
        return jsonify({"status": "error", "reason": "password is wrong"}), 401
    uid = g.user_id
    # a home this person owns alone passes to its longest-standing caregiver
    for (sid,) in db().execute("SELECT site_id FROM grants WHERE user_id=? AND role='owner'", (uid,)).fetchall():
        others = db().execute("SELECT COUNT(*) FROM grants WHERE site_id=? AND role='owner' AND user_id<>?", (sid, uid)).fetchone()[0]
        if not others:
            nxt = db().execute("SELECT user_id FROM grants WHERE site_id=? AND user_id<>? ORDER BY rowid LIMIT 1", (sid, uid)).fetchone()
            if nxt:
                db().execute("UPDATE grants SET role='owner' WHERE site_id=? AND user_id=?", (sid, nxt[0]))
    for sql in ("DELETE FROM tokens WHERE user_id=?", "DELETE FROM grants WHERE user_id=?",
                "DELETE FROM push_tokens WHERE user_id=?",
                "DELETE FROM verify_codes WHERE user_id=?", "DELETE FROM users WHERE id=?"):
        db().execute(sql, (uid,))
    db().execute("DELETE FROM reset_codes WHERE email=?", (u["email"],))
    db().execute("UPDATE audit SET user_id=NULL WHERE user_id=?", (uid,))
    db().commit()
    audit("account_deleted", user_id=None)
    return jsonify({"status": "ok"})


# ---------------------------------------------------------------- proxy
@app.route("/s/<site_id>/", defaults={"path": ""}, methods=["GET", "POST", "DELETE", "PUT", "PATCH"])
@app.route("/s/<site_id>/<path:path>", methods=["GET", "POST", "DELETE", "PUT", "PATCH"])
@require_user
def proxy(site_id, path):
    allowed = {s["id"] for s in user_sites(g.user_id, g.is_admin)}
    if site_id not in allowed:
        return jsonify({"status": "error", "reason": "no access to this camera"}), 403
    s = sites()[site_id]
    # SECURITY_V1: the path is cleaned once and that one path is both checked and sent, so "./" or
    # "%2e" tricks cannot slip past the privacy lock or the view log.
    import posixpath
    path = posixpath.normpath("/" + path).lstrip("/")
    if path in (".", ""):
        path = ""
    # The camera pipeline's own routes (heartbeat, frames, fall events, debug) are for the pipeline,
    # never for a phone: a family account must not be able to fake a fall or an "online" camera.
    if path.startswith(PIPELINE_ONLY) and not g.is_admin:
        return jsonify({"status": "error", "reason": "not available from the app"}), 403
    if request.method != "GET":
        audit("%s /%s" % (request.method, path[:80]), site_id=site_id)
    target = "%s/%s" % (s["internal_url"].rstrip("/"), path)
    headers = {k: v for k, v in request.headers.items()
               if k.lower() not in HOP and k.lower() not in ("x-vigil-key", "authorization", "cookie")}
    headers["X-VIGIL-Key"] = s["api_key"]
    params = [(k, v) for k, v in request.args.items(multi=True) if k != "token"]
    streaming = path.startswith("camera/stream")
    if streaming:   # SECURITY_V1: one account cannot hold every gateway thread open with streams
        with _STREAM_LOCK:   # counted here, at the check, and given back when the response closes
            if _STREAMS.get(g.user_id, 0) >= MAX_STREAMS_PER_USER:
                return jsonify({"status": "error", "reason": "too many live views open on this account"}), 429
            _STREAMS[g.user_id] = _STREAMS.get(g.user_id, 0) + 1
    uid = g.user_id

    def _release():
        with _STREAM_LOCK:
            _STREAMS[uid] = max(0, _STREAMS.get(uid, 1) - 1)
    if streaming or path.startswith("camera/snapshot"):
        # PRIVACY_LOCK_V1: a locked camera only ever sends stick figures, whatever the app asks for.
        # VIEW_LOG_V1: opening video is written down, so the owner can see who looked and when.
        if _site_prefs(site_id).get("video_locked") == "1":
            params = [(k, v) for k, v in params if k != "view"] + [("view", "skeleton")]
        elif request.method == "GET" and request.args.get("view") != "skeleton":
            _log_view(site_id)
    try:
        r = requests.request(request.method, target, params=params, headers=headers,
                             data=request.get_data(), stream=True,
                             timeout=(5, None if streaming else 60))
    except requests.RequestException:
        if streaming:
            _release()
        return jsonify({"status": "error", "reason": "this camera's server is not responding"}), 502
    if r.status_code >= 500:   # ISSUES_V1: a camera server's own errors are counted too, by route
        try:
            route = _re.sub(r"/[0-9a-fA-F-]{6,}|/\d+", "/N", "/" + path.split("?")[0])[:80]
            k5 = (site_id, request.method, route, r.status_code)
            if time.time() - _SITE_5XX.get(k5, 0) < 60:   # at most one record a minute per route
                raise StopIteration
            _SITE_5XX[k5] = time.time()
            record_issue("site", ["camera server %d on %s %s" % (r.status_code, request.method, route)],
                         user_key=g.user_id, site=site_id, app_ver="site")
        except Exception:
            pass
    if r.ok and request.method == "POST":   # RESPONDER_V1
        m = _RESPONDED.match(path)
        if m:
            what = "checking" if m.group(2) == "ack" else (request.get_json(silent=True) or {}).get("outcome")
            threading.Thread(target=_tell_family, args=(s, int(m.group(1)), what, uid), daemon=True).start()
    out_headers = [(k, v) for k, v in r.raw.headers.items() if k.lower() not in HOP]
    out_headers.append(("Cache-Control", "no-store"))
    if not streaming:
        return Response(stream_with_context(r.iter_content(chunk_size=16384)), status=r.status_code,
                        headers=out_headers)
    was_locked, tok = _site_prefs(site_id).get("video_locked") == "1", _h(_token_from_request())

    def _while_allowed():
        """REVOKE_LIVE_V1: access is checked for as long as the picture is open, not only when it was opened. Someone
        removed, signed out, or watching video when the owner locks it to stick figures loses it within seconds."""
        look = time.time() + LIVE_RECHECK_S
        for chunk in r.iter_content(chunk_size=16384):
            if time.time() >= look:
                look = time.time() + LIVE_RECHECK_S
                if not _still_allowed(uid, site_id, tok, was_locked):
                    return
            yield chunk
    resp = Response(stream_with_context(_while_allowed()), status=r.status_code, headers=out_headers)
    resp.call_on_close(_release)
    resp.call_on_close(r.close)
    return resp


LIVE_RECHECK_S = 5


def _still_allowed(uid, site_id, tok, was_locked):
    try:
        c = sqlite3.connect(DB_PATH, timeout=10)
        try:
            ok = c.execute("SELECT 1 FROM tokens t JOIN users u ON u.id=t.user_id LEFT JOIN grants gr ON gr.user_id=u.id AND "
                           "gr.site_id=? WHERE t.token_hash=? AND u.id=? AND u.disabled=0 AND (u.is_admin=1 OR gr.site_id IS NOT NULL)",
                           (site_id, tok, uid)).fetchone()
            now_locked = c.execute("SELECT 1 FROM site_prefs WHERE site_id=? AND key='video_locked' AND value='1'", (site_id,)).fetchone()
        finally:
            c.close()
    except sqlite3.Error:
        return True                        # a busy database for a moment is not a reason to cut a family off
    return bool(ok) and (was_locked or not now_locked)


_RESPONDED = _re.compile(r"^alerts/(\d+)/(ack|outcome)$")
_TOLD = set()             # (site, alert, what, who): said once


def _tell_family(s, alert_id, what, user_id):
    """RESPONDER_V1: someone is on their way to a fall, or has found out what it was, and everyone else on
    that camera is told, so nobody has to wonder who is responding. Only for real fall alerts."""
    key = (s["id"], alert_id, what, user_id)
    if what not in ("checking", "real", "false_alarm") or key in _TOLD:
        return
    try:
        r = requests.get(s["internal_url"].rstrip("/") + "/alerts/all", headers={"X-VIGIL-Key": s["api_key"]}, timeout=10)
        a = next((x for x in (r.json() if r.ok else []) if x.get("id") == alert_id), None)
        if not a or a.get("alert_type") != "fall" or "TEST" in str(a.get("payload")).upper():
            return
        _TOLD.add(key)
        where = _room_name(s["id"]) + (", " + _home_name(s["id"]) if _home_name(s["id"]) else "")
        title, body = {
            # no names in a push (the website's promise): the app shows who, behind the phone's lock
            "checking": ("Someone is checking on them", "About the possible fall in %s. Open VIGIL to see who." % where),
            "real": ("It was a real fall", "Confirmed in %s. Open VIGIL to see who is there." % where),
            "false_alarm": ("All clear", "Someone checked. The alert in %s was a false alarm." % where)}[what]
        others = [u for u in _site_user_ids(s["id"]) if u != user_id]
        if others:
            send_apns(others, title, body, site_id=s["id"], kind="status", urgent=what == "real")
    except Exception as e:
        print("[RESPONDER] %s" % e, flush=True)


_SITE_5XX = {}
PIPELINE_ONLY = ("camera/heartbeat", "camera/snapshot/post", "sync/camera", "activity/event", "persons/detect",
                 "persons/activity", "face/event", "sensor/event", "alert/fall", "alert/stillness", "alert/bed_",
                 "alert/health_signal", "debug/")
MAX_STREAMS_PER_USER = int(os.environ.get("VIGIL_MAX_STREAMS_PER_USER", "6"))
_STREAMS = {}
_STREAM_LOCK = threading.Lock()


_VIEW_SEEN = {}


def _log_view(site_id, kind="live_video"):
    """One line per person per camera per 10 minutes, however many frames they pull."""
    key = (g.user_id, site_id, kind)
    now = time.time()
    if now - _VIEW_SEEN.get(key, 0) < 600:
        return
    _VIEW_SEEN[key] = now
    if len(_VIEW_SEEN) > 5000:
        for k in [k for k, v in _VIEW_SEEN.items() if now - v > 600]:
            _VIEW_SEEN.pop(k, None)
    audit(kind, site_id=site_id)


@app.route("/auth/site/<site_id>/views")
@require_user
def site_views(site_id):
    """VIEW_LOG_V1: who opened this camera's video, newest first. Everyone with access can see it."""
    if not (_role(site_id) or g.is_admin):
        return jsonify({"status": "error", "reason": "not your camera"}), 403
    rows = db().execute("SELECT a.at, u.name, u.email FROM audit a LEFT JOIN users u ON u.id=a.user_id "
                        "WHERE a.site_id=? AND a.action='live_video' ORDER BY a.id DESC LIMIT 50", (site_id,)).fetchall()
    return jsonify({"status": "ok", "video_locked": _site_prefs(site_id).get("video_locked") == "1",
                    "views": [{"at": r["at"] + "Z", "name": r["name"] or (r["email"] or "").split("@")[0] or "Someone"} for r in rows]})


@app.route("/overview")
@require_user
def overview():
    """ROOMS_V1: every camera this person can see, with what needs attention, in one call.
    Each camera is asked in parallel with a short wait, so one slow room does not hold up the board."""
    mine = user_sites(g.user_id, g.is_admin)
    names, prefs = _site_names(), _site_prefs()

    def ask(s):
        out = dict(public_site(s, names, prefs), unseen=None, unseen_falls=None, oldest_unseen_at=None, person_present=None)
        h = {"X-VIGIL-Key": s["api_key"]}
        base = s["internal_url"].rstrip("/")
        try:
            a = requests.get(base + "/alerts/unseen", headers=h, timeout=3).json()
            out.update(unseen=a.get("unseen"), unseen_falls=a.get("unseen_falls"), oldest_unseen_at=a.get("oldest_unseen_at"))
            c = requests.get(base + "/camera/status", headers=h, timeout=3).json()
            out["person_present"] = bool(c.get("person_present"))
            if out["online"] is None:
                out["online"] = bool(c.get("online"))
        except Exception:
            pass
        return out

    rows = []
    threads = [threading.Thread(target=lambda s=s: rows.append(ask(s)), daemon=True) for s in mine]
    for th in threads:
        th.start()
    for th in threads:
        th.join(timeout=7)
    order = {s["id"]: i for i, s in enumerate(mine)}
    rows.sort(key=lambda r: (-(r["unseen_falls"] or 0), 0 if r["online"] is False else 1, -(r["unseen"] or 0), order.get(r["id"], 0)))
    return jsonify({"status": "ok", "rooms": rows,
                    "open_falls": sum(r["unseen_falls"] or 0 for r in rows),
                    "offline": sum(1 for r in rows if r["online"] is False)})


# ---------------------------------------------------------------- watchdog
_STATUS = {}


def _push(topic, title, message, priority="high"):
    if not topic:
        return
    try:
        requests.post("%s/%s" % (NTFY_SERVER, topic), data=message.encode("utf-8"),
                      headers={"Title": title, "Priority": priority, "Tags": "warning"}, timeout=10)
    except requests.RequestException:
        pass


# APPLE_PUSH_V1 ------------------------------------------------------------
# Alerts go straight to the VIGIL app through Apple's push service. Needs
# /config/apns.json {"key_id", "team_id", "bundle_id"} and /config/apns_key.p8
# (written by vigilctl.py apns). Until then this is a no-op and ntfy carries on.
APNS_CFG = os.path.join(CONFIG_DIR, "apns.json")
APNS_KEY = os.path.join(CONFIG_DIR, "apns_key.p8")
_APNS = {"jwt": None, "at": 0.0, "client": None}


def apns_config():
    try:
        with open(APNS_CFG) as f:
            c = json.load(f)
        with open(APNS_KEY) as f:
            c["key"] = f.read()
        return c if c.get("key_id") and c.get("team_id") else None
    except Exception:
        return None


def _apns_jwt(c):
    ident = (c["key_id"], c["team_id"], hashlib.sha256(c["key"].encode()).hexdigest())
    if _APNS["jwt"] and _APNS.get("ident") == ident and time.time() - _APNS["at"] < 2400:   # fresh at least hourly
        return _APNS["jwt"]
    _APNS["ident"] = ident                                      # new key or IDs: never reuse the old token
    import jwt                                                  # PyJWT with cryptography (ES256)
    _APNS["jwt"] = jwt.encode({"iss": c["team_id"], "iat": int(time.time())}, c["key"],
                              algorithm="ES256", headers={"kid": c["key_id"]})
    _APNS["at"] = time.time()
    return _APNS["jwt"]


def _apns_client():
    if _APNS["client"] is None:
        import httpx
        _APNS["client"] = httpx.Client(http2=True, timeout=10)
    return _APNS["client"]


def send_apns(user_ids, title, body, site_id=None, kind="alert", urgent=False):
    """Push to every phone of these users. Returns how many phones accepted it."""
    c = apns_config()
    if not c or not user_ids:
        return 0
    con = sqlite3.connect(DB_PATH, timeout=10)
    q = ",".join("?" * len(user_ids))
    rows = con.execute("SELECT token, env FROM push_tokens WHERE user_id IN (%s)" % q, list(user_ids)).fetchall()
    payload = {"aps": {"alert": {"title": title, "body": body}, "sound": "default",
                       "interruption-level": "time-sensitive" if urgent else "active"},
               "site": site_id, "kind": kind}
    ok = 0
    hdr = {"apns-topic": c.get("bundle_id", "com.rushilmohan.vigilapp"), "apns-push-type": "alert",
           "apns-priority": "10"}
    for token, env in rows:
        # A phone running a build from Xcode uses Apple's sandbox; TestFlight and the
        # App Store use production. Try the remembered one, then the other.
        order = ["sandbox", "production"] if env == "sandbox" else ["production", "sandbox"]
        try:
            for i, e in enumerate(order):
                host = "api.sandbox.push.apple.com" if e == "sandbox" else "api.push.apple.com"
                r = _apns_client().post("https://%s/3/device/%s" % (host, token), json=payload,
                                        headers=dict(hdr, authorization="bearer " + _apns_jwt(c)))
                if r.status_code == 200:
                    ok += 1
                    con.execute("UPDATE push_tokens SET last_ok=?, env=? WHERE token=?", (time.time(), e, token))
                    break
                if r.status_code == 400 and "BadDeviceToken" in r.text and i == 0:
                    continue                                    # wrong environment for this build
                if r.status_code == 403 and "ProviderToken" in r.text:
                    _APNS["jwt"] = None                         # wrong key or IDs: rebuild next time
                    print("[APNS] Apple refused the key: check the Key ID and Team ID (vigilctl.py apns)", flush=True)
                    break
                if r.status_code == 410 or (r.status_code == 400 and "BadDeviceToken" in r.text):
                    con.execute("DELETE FROM push_tokens WHERE token=?", (token,))   # app deleted
                else:
                    print("[APNS] %s %s" % (r.status_code, r.text[:200]), flush=True)
                break
        except Exception as e:
            print("[APNS] %s" % e, flush=True)
    con.commit()
    con.close()
    return ok


def _site_user_ids(site_id):
    con = sqlite3.connect(DB_PATH, timeout=10)
    ids = [r[0] for r in con.execute("""SELECT DISTINCT u.id FROM users u LEFT JOIN grants g
                                        ON g.user_id=u.id AND g.site_id=?
                                        WHERE u.disabled=0 AND (g.site_id IS NOT NULL OR u.is_admin=1)""", (site_id,))]
    con.close()
    return ids


def _alert_site(s, title, message, priority="high"):
    phones = 0
    try:
        phones = send_apns(_site_user_ids(s["id"]), title, message, site_id=s["id"], kind="status",
                           urgent=priority == "urgent") or 0
    except Exception as e:
        print("[APNS] %s" % e, flush=True)
    if not phones:          # ONE_ALERT_V1: ntfy only when no phone got the app's own notification
        _push(s.get("ntfy_topic"), title, message, priority)


@app.route("/auth/push-token", methods=["POST", "DELETE"])
@require_user
def push_token():
    body = request.get_json(silent=True) or {}
    tok = "".join(ch for ch in str(body.get("token") or "") if ch in "0123456789abcdefABCDEF")
    if len(tok) < 32:
        return jsonify({"status": "error", "reason": "no token"}), 400
    if request.method == "DELETE":
        db().execute("DELETE FROM push_tokens WHERE token=? AND user_id=?", (tok, g.user_id))
    else:
        env = "sandbox" if body.get("env") == "sandbox" else "production"
        db().execute("INSERT OR REPLACE INTO push_tokens (token, user_id, env, created) VALUES (?,?,?,?)",
                     (tok, g.user_id, env, time.time()))
    db().commit()
    return jsonify({"status": "ok", "push_ready": bool(apns_config())})


@app.route("/internal/push/<site_id>", methods=["POST"])
def internal_push(site_id):
    """A camera's own alerts (falls, night, stillness) reach its family's phones."""
    s_ = sites().get(site_id)
    if not s_ or not s_.get("api_key") or not hmac.compare_digest(request.headers.get("X-VIGIL-Key", ""), s_["api_key"]):
        return jsonify({"status": "error"}), 403
    body = request.get_json(silent=True) or {}
    title = str(body.get("title") or "VIGIL")[:120]
    msg = str(body.get("message") or "")[:400]
    room, home = _room_name(site_id), _home_name(site_id)                   # HOMES_V1: which room, which home
    msg = ("%s (%s%s)" % (msg, room, ", " + home if home and home.lower() != room.lower() else "")).strip()
    n = send_apns(_site_user_ids(site_id), title, msg, site_id=site_id, kind=str(body.get("kind") or "alert")[:20],
                  urgent=body.get("priority") in ("urgent", "high"))
    return jsonify({"status": "ok", "phones": n})


def _site_emails(site_id):
    """Everyone granted this camera who wants email alerts (admins included)."""
    try:
        c = sqlite3.connect(DB_PATH, timeout=10)
        rows = c.execute("""SELECT DISTINCT u.email FROM users u
                            LEFT JOIN grants g ON g.user_id=u.id AND g.site_id=?
                            WHERE u.disabled=0 AND COALESCE(u.email_alerts,1)=1 AND COALESCE(u.email_verified,1)=1
                              AND g.site_id IS NOT NULL""",
                         (site_id,)).fetchall()
        c.close()
        return [r[0] for r in rows]
    except Exception:
        return []


def _email_site(s, subject, body):
    for to in _site_emails(s["id"]):
        send_email(to, subject, body)


# ALERT_EMAIL_V1: every new alert on a camera is emailed to its caregivers.
_ALERT_TEXT = {
    "fall": ("Possible fall", "VIGIL saw a possible fall. Please check on them now, and tap \"I'm checking\" in the app."),
    "stillness": ("No movement", "VIGIL has seen no movement for an unusually long time. Please check on them."),
    "bed_exit": ("Up during the night", "VIGIL saw them get up from bed during the night."),
    "bed_sitting": ("Sitting up in bed", "VIGIL saw them sit up in bed during the night; they may be about to get up."),
    "health_signal": ("Change noted", "VIGIL noticed a change from their usual pattern. Open the app to see it."),
}


def _alert_email_once():
    c = sqlite3.connect(DB_PATH, timeout=10)
    for s in list(sites().values()):
        try:
            r = requests.get(s["internal_url"].rstrip("/") + "/alerts/all",
                             headers={"X-VIGIL-Key": s["api_key"]}, timeout=10)
            alerts = r.json() if r.ok else []
        except Exception:
            continue
        if not isinstance(alerts, list):
            continue
        ids = [int(a.get("id") or 0) for a in alerts]
        top = max(ids) if ids else 0
        row = c.execute("SELECT last_alert_id FROM site_state WHERE site_id=?", (s["id"],)).fetchone()
        if row is None or top < (row[0] or 0):
            c.execute("INSERT OR REPLACE INTO site_state VALUES (?,?)", (s["id"], top))   # start fresh, no backlog
            c.commit()
            continue
        last = row[0] or 0
        for a in sorted((a for a in alerts if int(a.get("id") or 0) > last), key=lambda a: int(a["id"])):
            kind = a.get("alert_type")
            payload = a.get("payload") or {}
            if "TEST" in str(payload).upper() or kind not in _ALERT_TEXT:
                continue
            title, text = _ALERT_TEXT[kind]
            if kind == "fall" and "floor" in str(payload).lower():
                title, text = "Person on the floor", "Someone has been on the floor for over a minute. Please check on them now."
            when = str(a.get("detected_at") or "")[:16].replace("T", " ")
            where = _room_name(s["id"]) + (", " + _home_name(s["id"]) if _home_name(s["id"]) else "")   # HOMES_V1
            _email_site(s, "VIGIL: %s (%s)" % (title, where),
                        "%s\n\nRoom: %s\nTime: %s (camera's local time)\n\nOpen the VIGIL app to see details "
                        "and the stick-figure replay.\n\n- VIGIL" % (text, where, when))
        c.execute("INSERT OR REPLACE INTO site_state VALUES (?,?)", (s["id"], top))
        c.commit()
    c.close()


def alert_email_loop():
    while True:
        if email_enabled():
            try:
                _alert_email_once()
            except Exception as e:
                print("[EMAIL] alert loop error: %s" % e, flush=True)
        time.sleep(15)


def _check_site(s):
    """A site is online when its camera pipeline sent a heartbeat recently."""
    try:
        r = requests.get(s["internal_url"].rstrip("/") + "/camera/status",
                         headers={"X-VIGIL-Key": s["api_key"]}, timeout=8)
        d = r.json() if r.ok else {}
    except Exception:
        d = {}
    age = None
    if isinstance(d.get("last_seen_minutes_ago"), (int, float)):
        age = float(d["last_seen_minutes_ago"]) * 60.0
    for k in ("seconds_since_heartbeat", "age_s", "heartbeat_age_s"):
        if age is not None:
            break
        if isinstance(d.get(k), (int, float)):
            age = float(d[k])
            break
    if age is None and d.get("last_heartbeat"):
        try:
            t = datetime.fromisoformat(str(d["last_heartbeat"]).replace("Z", "+00:00"))
            if t.tzinfo is None:
                t = t.replace(tzinfo=timezone.utc) if d.get("utc") else t.astimezone()
            age = time.time() - t.timestamp()
        except Exception:
            age = None
    if age is None and isinstance(d.get("online"), bool):
        age = 0 if d["online"] else OFFLINE_AFTER_S + 1
    return d, age


CONFIRM_CHECKS = int(os.environ.get("VIGIL_OFFLINE_CONFIRM_CHECKS", "2"))
_TRANSITIONS_LOG = os.path.join(DATA_DIR, "camera_transitions.jsonl")


def _note_transition(site_id, what, age, reach):
    """STEADY_OFFLINE_V1: every offline / back-online change is written down with why, so a camera
    that goes up and down can be diagnosed later (vigilctl flaps)."""
    box = _RELAY.get(site_id) or {}
    rec = {"at": time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime()), "site": site_id, "what": what,
           "heartbeat_age_s": None if age is None else round(age), "camera_server_reachable": reach,
           "box_state": box.get("state"), "box_signal_dbm": box.get("signal_dbm"), "box_wifi": box.get("wifi"),
           "box_report_age_s": round(time.time() - box["at"]) if box.get("at") else None}
    try:
        with open(_TRANSITIONS_LOG, "a") as f:
            f.write(json.dumps(rec) + "\n")
    except OSError:
        pass


def watchdog_tick(now=None):
    """One check of every camera. STEADY_OFFLINE_V1:
    - Not reaching the camera's server for a moment (a Tailscale or network blip, the server restarting
      after an update) is not "offline": the age then counts from the last heartbeat actually seen.
    - Offline is announced only when it is still offline on the next check too (one more minute), so a
      single slow answer never sends an offline + back-online pair. Still within the pilot's 5 minutes.
    - "Back online" is sent only if "offline" was sent."""
    now = now or time.time()
    for s in list(sites().values()):
        d, age = _check_site(s)
        prev = _STATUS.get(s["id"], {})
        reach = bool(d)
        if age is None and prev.get("last_seen"):
            age = now - prev["last_seen"]          # unreachable now: count from the last real heartbeat
        stale = not (age is not None and age <= OFFLINE_AFTER_S)
        streak = (prev.get("stale_streak", 0) + 1) if stale else 0
        st = {"checked": now, "age_s": age, "stale_streak": streak, "reachable": reach,
              "last_seen": (now - age) if (age is not None and reach) else prev.get("last_seen")}
        name = (_site_names().get(s["id"], (None,))[0]) or s.get("name", s["id"])   # SITE_NAMES_V1
        was = prev.get("online")
        if not stale:
            st["online"] = True
            if was is False and prev.get("announced"):
                _note_transition(s["id"], "back online", age, reach)
                _alert_site(s, "VIGIL: monitoring restored",
                            "The camera '%s' is back online." % name, priority="default")
                _email_site(s, "VIGIL: camera back online (%s)" % name,
                            "The camera '%s' is working again.\n\n- VIGIL" % name)
        elif was is True:
            if streak >= CONFIRM_CHECKS:
                st.update(online=False, offline_since=now, last_push=now, announced=True)
                _note_transition(s["id"], "offline", age, reach)
                _alert_site(s, "VIGIL: monitoring offline",
                      "The camera '%s' stopped sending data. Falls will not be detected until it is back. "
                      "Check its power and Wi-Fi." % name, priority="urgent")
                _email_site(s, "VIGIL: camera offline (%s)" % name,
                            "The camera '%s' stopped sending data, so falls cannot be detected right now.\n\n"
                            "Please check that the camera and the small VIGIL box next to it are plugged in, and that "
                            "the Wi-Fi is working. Unplugging both for 10 seconds and plugging them back in fixes most "
                            "problems.\n\n- VIGIL" % name)
            else:
                st["online"] = True                 # one stale check: wait for the next before saying anything
        elif was is False:
            st.update(online=False, offline_since=prev.get("offline_since", now),
                      last_push=prev.get("last_push", now), announced=prev.get("announced", False))
            if now - st["last_push"] > 3600:
                st["last_push"] = now
                _alert_site(s, "VIGIL: still offline",
                      "The camera '%s' has been offline for %d minutes." %
                      (name, (now - st["offline_since"]) / 60))
        else:
            # Never seen online since the gateway started: warn once after 15 min.
            st["first_check"] = prev.get("first_check", now)
            if now - st["first_check"] > 900:
                st.update(online=False, offline_since=st["first_check"], last_push=now, announced=True)
                _note_transition(s["id"], "never connected", age, reach)
                _alert_site(s, "VIGIL: camera not connected",
                      "The camera '%s' has not sent any data. Falls will not be detected until it does. "
                      "Check its power, Wi-Fi and RTMP settings." % name, priority="urgent")
            else:
                st["online"] = None
        _STATUS[s["id"]] = st
        try:
            _check_sensors(s)
        except Exception as e:                       # never stops the camera checks
            print("[SENSOR] %s" % e, flush=True)


SENSOR_QUIET_S = int(os.environ.get("VIGIL_SENSOR_QUIET_S", "960"))    # it reports every 5 minutes: three missed
SENSOR_OLD_NEWS_S = 6 * 3600


def _check_sensors(s):
    """SENSOR_OFFLINE_V1: a bathroom sensor that stops is as serious as a camera that stops, and nobody was
    told. Same manners as the cameras: said once, only when a second check agrees, and again when it is back."""
    try:
        r = requests.get(s["internal_url"].rstrip("/") + "/sensors", headers={"X-VIGIL-Key": s["api_key"]}, timeout=8)
        rows = r.json() if r.ok else None
    except Exception:
        rows = None
    if not isinstance(rows, list):
        return                                       # not reachable, or an older server: nothing learned
    known = {x["id"]: x for x in _SENSORS.get(s["id"], [])}
    out = []
    for row in rows:
        quiet = row.get("quiet_s")
        if not row.get("sensor_id") or not isinstance(quiet, (int, float)):
            continue
        room, was = str(row.get("room") or "Bathroom"), known.get(row["sensor_id"])
        x = {"id": row["sensor_id"], "room": room, "quiet_min": int(quiet // 60),
             "streak": (was or {}).get("streak", 0) + 1 if quiet > SENSOR_QUIET_S else 0, "told": (was or {}).get("told", False)}
        x["online"] = x["streak"] < CONFIRM_CHECKS if x["streak"] and (was is None or was["online"]) else not x["streak"]
        where = room.lower() if room[:1].isupper() and room[1:].islower() else room
        if was is None and quiet > SENSOR_OLD_NEWS_S:
            x.update(online=False, told=True)        # VIGIL Cloud restarted; the family heard this long ago
        elif not x["online"] and not x["told"]:
            x["told"] = True
            _alert_site(s, "VIGIL: %s sensor offline" % where,
                        "The sensor in the %s stopped reporting. Falls there will not be detected until it is back. "
                        "Check that it is plugged in and that its wires are in place." % where, priority="urgent")
        elif x["online"] and x["told"]:
            x["told"] = False
            _alert_site(s, "VIGIL: %s sensor working again" % where, "The sensor in the %s is reporting again." % where, priority="default")
        out.append(x)
    _SENSORS[s["id"]] = out


def watchdog_loop():
    while True:
        try:
            watchdog_tick()
        except Exception as e:
            print("[watchdog] %s" % e, flush=True)
        try:
            fleet_digest()
        except Exception as e:
            print("[digest] %s" % e, flush=True)
        time.sleep(60)


def _admin_emails():
    """Works from the background watchdog too (no request context)."""
    try:
        c = sqlite3.connect(DB_PATH, timeout=10)
        rows = c.execute("SELECT email FROM users WHERE is_admin=1 AND COALESCE(disabled,0)=0").fetchall()
        c.close()
        return [r[0] for r in rows]
    except Exception:
        return []


def fleet_lines():
    out = []
    names = _site_names()
    for sid, s_ in sorted(sites().items()):
        st, r = _STATUS.get(sid, {}), _RELAY.get(sid) or {}
        box_age = time.time() - r["at"] if r.get("at") else None
        flags = []
        if st.get("online") is False:
            flags.append("CAMERA OFFLINE %d min" % ((time.time() - st.get("offline_since", time.time())) / 60))
        if r and (box_age is None or box_age > 300) and st.get("online") is not True:
            flags.append("box last heard %s" % ("never" if box_age is None else "%d min ago" % (box_age / 60)))
        if r.get("power_low_now"):
            flags.append("POWER LOW NOW")
        elif r.get("power_low_since_boot"):
            flags.append("power dipped")
        if (r.get("temp_c") or 0) >= 75:
            flags.append("HOT %s C" % r["temp_c"])
        out.append("%-8s %-22s %s | box: %s, Wi-Fi %s %s, code %s%s" % (
            sid, (names.get(sid, (None,))[0] or s_.get("name", sid))[:22],
            "online" if st.get("online") else ("OFFLINE" if st.get("online") is False else "unknown"),
            r.get("state") or "-", r.get("wifi") or "-", ("%s dBm" % r["signal_dbm"]) if r.get("signal_dbm") else "",
            (r.get("code") or "-")[:7], ("   <-- " + ", ".join(flags)) if flags else ""))
    return out


def disk_line():
    """DISK_WATCH_V1: a full disk stops every camera's records at once, so it is in the daily email."""
    try:
        d = shutil.disk_usage(DATA_DIR)
    except OSError:
        return "Cloud server disk: could not be read"
    pct = round(100.0 * d.used / d.total)
    return "Cloud server disk: %d%% used, %d GB free%s" % (pct, d.free // 10**9, "   <-- nearly full" if pct >= 85 else "")


_DIGEST = {"day": None}
DIGEST_HOUR_UTC = int(os.environ.get("VIGIL_DIGEST_HOUR_UTC", "16"))      # 8 am in Seattle


def fleet_digest(now=None):
    """FLEET_DIGEST_V1: once a day, every admin gets one email with the state of every camera and box,
    problems first, so a weak charger, a box gone quiet or old code is seen at home before a family
    has to call."""
    now = now or time.time()
    t = time.gmtime(now)
    day = time.strftime("%Y-%m-%d", t)
    if t.tm_hour != DIGEST_HOUR_UTC or _DIGEST["day"] == day:
        return False
    _DIGEST["day"] = day
    lines = fleet_lines()
    disk = disk_line()
    bad = [l for l in lines + [disk] if "<--" in l]
    try:
        c = _issues_db()
        c.execute("DELETE FROM reports WHERE at < datetime('now', '-90 days')")   # keep 90 days of reports
        c.commit()
        c.close()
        iss = top_issues(days=7, limit=5)
    except Exception:
        iss = []
    issue_txt = ("\n".join("%-12s %-7s %d people, %d times, last %s: %s%s" % (
        i["fp"], i["kind"], i["people"], i["events"], i["last_seen"][5:16], i["title"][:90],
        "  [fix drafted: %s]" % i["note"] if i["status"] == "drafted" and i["note"] else "") for i in iss)
        or "none open")
    body = ("%d camera(s), %d need a look.\n\n" % (len(lines), len(bad)) + "\n".join(bad + [l for l in lines + [disk] if l not in bad]) +
            "\n\nApp and server problems still open (last 7 days, most people first):\n" + issue_txt +
            "\n\nProblem reports from the app this day: %d (see %s)\n\n- VIGIL" % (_FEEDBACK_COUNT.get(day, 0), "feedback.jsonl"))
    for to in _admin_emails():
        send_email(to, "VIGIL fleet: %s%s" % ("all good" if not bad else "%d need a look" % len(bad), ", " + day), body)
    return True


_FEEDBACK_COUNT = {}
_FEEDBACK_RATE = {}

# ---------------------------------------------------------------- ISSUES_V1 (level 3 debugging)
# Every crash, error and problem report lands here grouped by root cause (a "fingerprint" of the
# error with numbers, ids and line positions taken out), counted by events and by people. The daily
# digest ranks them by people affected, and the triage agent reads them through /triage/issues to
# draft a failing test and the smallest fix for a human to review. Nothing here holds an email:
# people are counted by a one-way hash.
ISSUE_KINDS = ("crash", "stopped", "error", "report", "server", "site")


_ISSUES_READY = {"ok": False}


def _issues_db():
    c = sqlite3.connect(DB_PATH, timeout=10)
    c.row_factory = sqlite3.Row
    if _ISSUES_READY["ok"]:
        return c
    _ISSUES_READY["ok"] = True
    c.executescript("""
    CREATE TABLE IF NOT EXISTS reports (
        id TEXT PRIMARY KEY, at TEXT, user_hash TEXT, site TEXT, kind TEXT, fp TEXT, text TEXT,
        app TEXT, device TEXT, errors TEXT, crumbs TEXT, box TEXT, camera_online INTEGER);
    CREATE TABLE IF NOT EXISTS issues (
        fp TEXT PRIMARY KEY, title TEXT, kind TEXT, first_seen TEXT, last_seen TEXT,
        events INTEGER DEFAULT 0, users TEXT DEFAULT '[]', apps TEXT DEFAULT '[]',
        status TEXT DEFAULT 'open', note TEXT DEFAULT '', fixed_in TEXT DEFAULT '');
    CREATE TABLE IF NOT EXISTS gw_settings (key TEXT PRIMARY KEY, value TEXT);
    CREATE INDEX IF NOT EXISTS reports_fp_at ON reports (fp, at);
    CREATE INDEX IF NOT EXISTS reports_at ON reports (at);
    """)
    return c


_NUM_RE = _re.compile(r"0x[0-9a-fA-F]+|\b[0-9a-f]{8,}\b|\d+(\.\d+)?")
_QUOTE_RE = _re.compile(r"'[^']{0,80}'|\"[^\"]{0,80}\"")
_TS_RE = _re.compile(r"^\d{4}-\d\d-\d\dT[\d:.]+Z\s*")


def issue_fingerprint(kind, first_error, text=""):
    """Same root cause -> same fingerprint, whatever the numbers, ids, times or bundle positions."""
    if kind == "report" and not first_error:
        return "report-" + secrets.token_hex(5), ("Problem report: " + (text or "").strip())[:120]
    e = _TS_RE.sub("", first_error or kind).replace("FATAL ", "")
    parts = [p.strip() for p in e.split(" | ")]
    msg = parts[0]
    frame = ""
    for p in parts[1:]:
        m = _re.search(r"at ([A-Za-z_$][\w$.<>]*)", p)
        if m and m.group(1) not in ("anonymous", "apply", "call", "tryCallOne", "tryCallTwo", "doResolve"):
            frame = m.group(1)
            break
    norm = _NUM_RE.sub("N", _QUOTE_RE.sub("'S'", msg))
    norm = _re.sub(r"\s+", " ", norm).strip()[:200]
    fp = hashlib.sha1(("%s|%s|%s" % (kind, norm, frame)).encode()).hexdigest()[:12]
    title = (msg[:110] + (" (in %s)" % frame if frame else "")).strip()
    return fp, title


def record_issue(kind, errors=None, text="", user_key="", site="", app_ver="", device="", crumbs=None,
                 box=None, camera_online=None):
    """Returns (report_id, fp, is_new_issue, is_regression)."""
    kind = kind if kind in ISSUE_KINDS else "report"
    errors = [str(e)[:500] for e in (errors or [])][:20]
    fp, title = issue_fingerprint(kind, errors[0] if errors else "", text)
    rid = secrets.token_hex(6)
    now = time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime())
    uh = hashlib.sha256(("vigil-people|" + str(user_key)).encode()).hexdigest()[:10] if user_key else ""
    c = _issues_db()
    try:
        c.execute("INSERT INTO reports VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                  (rid, now, uh, site, kind, fp, (text or "")[:4000], app_ver[:40], device[:80], json.dumps(errors),
                   json.dumps([str(x)[:200] for x in (crumbs or [])][-40:]), json.dumps(box) if box else None,
                   None if camera_online is None else int(bool(camera_online))))
        row = c.execute("SELECT * FROM issues WHERE fp=?", (fp,)).fetchone()
        new = row is None
        regression = bool(row and row["status"] == "fixed")
        if new:
            c.execute("INSERT INTO issues (fp, title, kind, first_seen, last_seen, events, users, apps) VALUES (?,?,?,?,?,1,?,?)",
                      (fp, title, kind, now, now, json.dumps([uh] if uh else []), json.dumps([app_ver] if app_ver else [])))
        else:
            users = set(json.loads(row["users"] or "[]")); apps = list(json.loads(row["apps"] or "[]"))
            if uh:
                users.add(uh)
            if app_ver and app_ver not in apps:
                apps = (apps + [app_ver])[-10:]
            c.execute("UPDATE issues SET last_seen=?, events=events+1, users=?, apps=?, status=? WHERE fp=?",
                      (now, json.dumps(sorted(users)[:500]), json.dumps(apps),
                       "open" if regression else row["status"], fp))
        c.commit()
    finally:
        c.close()
    return rid, fp, new, regression


def top_issues(days=7, limit=5, status=("open",)):
    c = _issues_db()
    try:
        rows = c.execute("SELECT * FROM issues WHERE last_seen >= datetime('now', ?) AND status IN (%s)"
                         % ",".join("?" * len(status)), ("-%d days" % days,) + tuple(status)).fetchall()
    finally:
        c.close()
    out = [dict(r, people=len(json.loads(r["users"] or "[]"))) for r in rows]
    out.sort(key=lambda r: (r["kind"] == "report", -r["people"], -r["events"]))
    return out[:limit]


@app.route("/feedback", methods=["POST"])
@require_user
def feedback():
    """REPORT_PROBLEM_V1 + ISSUES_V1: "Report a problem" in the app, app crashes and app errors.
    Saved with what the app did just before (breadcrumbs) and what the camera's box was doing, grouped
    into issues. Admins get an email for every report a person wrote, and for a crash only the first
    time it is seen (or when one marked fixed comes back), so the inbox is not flooded by repeats."""
    hour = int(time.time() // 3600)
    k = (g.user_id, hour)
    _FEEDBACK_RATE[k] = _FEEDBACK_RATE.get(k, 0) + 1
    if _FEEDBACK_RATE[k] > 20:
        return jsonify({"status": "error", "reason": "Too many reports this hour."}), 429
    b = request.get_json(silent=True) or {}
    site_id = str(b.get("site_id") or "")[:40]
    if site_id and not (_role(site_id) or g.is_admin):
        site_id = ""
    row = db().execute("SELECT email FROM users WHERE id=?", (g.user_id,)).fetchone()
    who = row[0] if row else str(g.user_id)
    kind = str(b.get("kind") or ("crash" if b.get("crash") else "report"))
    kind = kind if kind in ("crash", "stopped", "error", "report") else "report"
    text = str(b.get("text") or "")[:4000]
    errors = [str(e)[:500] for e in (b.get("errors") or [])][:20]
    crumbs = [str(x)[:200] for x in (b.get("crumbs") or [])][-40:]
    box = _RELAY.get(site_id) if site_id else None
    cam = (_STATUS.get(site_id) or {}).get("online") if site_id else None
    # A note added to an earlier crash ("what were you doing?") goes onto that crash's report.
    follow = str(b.get("follow_up") or "")[:20]
    if follow and text:
        c = _issues_db()
        try:
            me = hashlib.sha256(("vigil-people|" + str(g.user_id)).encode()).hexdigest()[:10]
            r0 = c.execute("SELECT fp FROM reports WHERE id=? AND user_hash=?", (follow, me)).fetchone()
            if r0:
                c.execute("UPDATE reports SET text=? WHERE id=?", (text, follow))
                c.commit()
                for to in _admin_emails():
                    send_email(to, "VIGIL crash note from %s" % who, "On crash %s (issue %s) they wrote:\n\n%s" % (follow, r0[0], text))
                return jsonify({"status": "ok", "report_id": follow, "issue": r0[0]})
            return jsonify({"status": "error", "reason": "no such report"}), 404
        finally:
            c.close()
    rid, fp, new, regression = record_issue(kind, errors, text, g.user_id, site_id, str(b.get("app_version") or ""),
                                            str(b.get("device") or ""), crumbs, box, cam)
    rec = {"at": time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime()), "user": who, "site": site_id,
           "kind": kind, "text": text, "app": str(b.get("app_version") or "")[:40],
           "device": str(b.get("device") or "")[:80], "errors": errors, "crumbs": crumbs[-15:],
           "box": box, "camera_online": cam, "report_id": rid, "issue": fp}
    try:
        with open(os.path.join(DATA_DIR, "feedback.jsonl"), "a") as f:
            f.write(json.dumps(rec) + "\n")
    except OSError:
        pass
    day = time.strftime("%Y-%m-%d", time.gmtime())
    _FEEDBACK_COUNT[day] = _FEEDBACK_COUNT.get(day, 0) + 1
    if kind == "report" or ((kind in ("crash", "stopped")) and (new or regression)):
        tag = " NEW" if new and kind != "report" else (" CAME BACK" if regression else "")
        body = "\n".join("%s: %s" % (k2, json.dumps(v) if isinstance(v, (dict, list)) else v) for k2, v in rec.items())
        for to in _admin_emails():
            send_email(to, "VIGIL %s%s from %s%s" % (kind, tag, who, (" (" + site_id + ")") if site_id else ""), body)
    audit("feedback", site_id=site_id or None)
    return jsonify({"status": "ok", "report_id": rid, "issue": fp})


def _triage_ok():
    """The triage agent's own read-and-mark key (vigilctl triage-token), or an admin's sign-in."""
    t = request.headers.get("X-VIGIL-Triage", "")
    if t:
        c = _issues_db()
        try:
            r = c.execute("SELECT value FROM gw_settings WHERE key='triage_token_sha256'").fetchone()
        finally:
            c.close()
        return bool(r and r[0] and hmac.compare_digest(r[0], _h(t)))
    tok = _token_from_request()
    if not tok:
        return False
    row = db().execute("SELECT u.is_admin, t.expires_at FROM tokens t JOIN users u ON u.id=t.user_id WHERE t.token_hash=?",
                       (_h(tok),)).fetchone()
    return bool(row and row["is_admin"] and row["expires_at"] > time.time())


@app.route("/triage/issues")
def triage_issues():
    """ISSUES_V1: issues ranked by people affected, each with its latest reports (no emails)."""
    if not _triage_ok():
        return jsonify({"status": "error", "reason": "not allowed"}), 401
    days = min(int(request.args.get("days", "14") or 14), 90)
    st = tuple(x for x in (request.args.get("status") or "open").split(",") if x in ("open", "drafted", "fixed", "ignored"))
    out = top_issues(days, int(request.args.get("limit", "20") or 20), st or ("open",))
    c = _issues_db()
    try:
        for i in out:
            i["users"] = None
            i["apps"] = json.loads(i["apps"] or "[]")
            i["samples"] = [dict(r, errors=json.loads(r["errors"] or "[]"), crumbs=json.loads(r["crumbs"] or "[]"),
                                 box=json.loads(r["box"]) if r["box"] else None)
                            for r in c.execute("SELECT * FROM reports WHERE fp=? ORDER BY at DESC LIMIT 3", (i["fp"],))]
    finally:
        c.close()
    return jsonify({"status": "ok", "issues": out})


@app.route("/triage/issues/<fp>", methods=["POST"])
def triage_mark(fp):
    """The agent marks an issue 'drafted' (with the branch of its fix), a person marks it 'fixed'
    (with the build) or 'ignored'. A 'fixed' issue that happens again opens itself again."""
    if not _triage_ok():
        return jsonify({"status": "error", "reason": "not allowed"}), 401
    b = request.get_json(silent=True) or {}
    status = b.get("status")
    if status not in ("open", "drafted", "fixed", "ignored"):
        return jsonify({"status": "error", "reason": "status must be open, drafted, fixed or ignored"}), 400
    c = _issues_db()
    try:
        n = c.execute("UPDATE issues SET status=?, note=?, fixed_in=? WHERE fp=?",
                      (status, str(b.get("note") or "")[:500], str(b.get("fixed_in") or "")[:40], fp[:20])).rowcount
        c.commit()
    finally:
        c.close()
    return jsonify({"status": "ok" if n else "error", "updated": n}), (200 if n else 404)


@app.errorhandler(500)
def _server_error(e):
    """ISSUES_V1: a gateway bug becomes an issue too, with the line it broke on."""
    import traceback
    d = g.pop("db", None)   # release this request's own (possibly half-written) connection first
    if d is not None:
        try:
            d.rollback()
            d.close()
        except Exception:
            pass
    orig = getattr(e, "original_exception", None) or e
    tb = traceback.extract_tb(orig.__traceback__) if getattr(orig, "__traceback__", None) else []
    where = " | ".join("at %s (gateway.py:%d)" % (f.name, f.lineno) for f in reversed(tb[-4:]))
    try:
        record_issue("server", ["%s: %s | %s" % (type(orig).__name__, str(orig)[:200], where)],
                     site=request.path[:60], app_ver="gateway")
    except Exception:
        pass
    return jsonify({"status": "error", "reason": "something went wrong on VIGIL's side; it has been noted"}), 500


@app.route("/sites/status")
@require_user
def sites_status():
    return jsonify({"status": "ok", "sites": [public_site(s) for s in user_sites(g.user_id, g.is_admin)]})


init_db()
if os.environ.get("VIGIL_WATCHDOG", "1") == "1":
    threading.Thread(target=watchdog_loop, daemon=True, name="watchdog").start()
    threading.Thread(target=alert_email_loop, daemon=True, name="alert-email").start()
    threading.Thread(target=home_sync_loop, daemon=True, name="home-sync").start()      # HOMES_V1

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=8080, threaded=True)
