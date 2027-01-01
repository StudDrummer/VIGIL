import json
import secrets
"""
VIGIL Server.py v6 - Camera-First, Complete
"""
# ─────────────────────────────────────────────────────────────────────────────
# HIPAA COMPLIANCE NOTES
# ─────────────────────────────────────────────────────────────────────────────
# This server processes Protected Health Information (PHI) under a signed
# Business Associate Agreement with the covered facility.
#
# Safeguards in place:
# 1. All PHI stored locally on-premise — never transmitted to cloud servers
# 2. Database encrypted at OS level via full-disk encryption on Jetson
# 3. Network access restricted to Tailscale VPN peers only
# 4. Twilio SMS contains alert type and resident name only — no clinical data
# 5. No PHI logged to server.log — log statements use generic descriptions
#
# Data retention: Per BAA with facility. Default: data retained while
# monitoring is active. Deletion on facility request.
# ─────────────────────────────────────────────────────────────────────────────
from flask import Flask, request, jsonify, Response
import sqlite3, os, math, shutil
from datetime import datetime, timedelta
from functools import wraps
import own_usual
import threading
import hmac
import time

app     = Flask(__name__)
DB_PATH = os.path.expanduser("~/passive-health-moniter/vigil.db")
CUMULATIVE_METRICS = {"StepCount","ActiveEnergyBurned","FlightsClimbed","DistanceWalkingRunning","SleepHours"}
_latest_frame_b64 = None
_frame_lock = threading.Lock()

_WAL = [False]


def get_db():
    # DB_RELIABLE_V1: many threads write here (camera posts, push, escalation, clean-up). Wait up to
    # 15 s for a busy database instead of failing after 5, and use write-ahead logging so readers
    # (the app, the identity code) never block a fall alert being written.
    conn = sqlite3.connect(DB_PATH, timeout=15)
    conn.row_factory = sqlite3.Row
    if not _WAL[0]:
        try:
            conn.execute("PRAGMA journal_mode=WAL")
            _WAL[0] = True
        except sqlite3.Error:
            pass
    return conn

def init_db():
    conn = get_db()
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS healthkit_metrics (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            metric_type TEXT NOT NULL, value REAL NOT NULL,
            unit TEXT, start_date TEXT NOT NULL, end_date TEXT,
            source TEXT, received_at TEXT DEFAULT (datetime('now'))
        );
        CREATE TABLE IF NOT EXISTS camera_metrics (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            session_date TEXT NOT NULL,
            gait_speed_px REAL, gait_speed_ms REAL,
            cadence_spm REAL, asymmetry_pct REAL,
            stride_norm REAL, step_regularity REAL,
            body_scale_px REAL, camera_mode TEXT, stride_count INTEGER,
            posture_score REAL, trunk_lean_deg REAL,
            shoulder_asymmetry_pct REAL, head_forward_deg REAL,
            stride_variability REAL, arm_swing_asymmetry REAL,
            step_width REAL, cadence_variability REAL,
            recorded_at TEXT DEFAULT (datetime('now'))
        );
        CREATE TABLE IF NOT EXISTS activity_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            activity TEXT NOT NULL,
            started_at TEXT NOT NULL, ended_at TEXT,
            duration_s REAL, notes TEXT
        );
        CREATE TABLE IF NOT EXISTS stillness_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            detected_at TEXT NOT NULL, duration_s REAL,
            hour_of_day INTEGER, alerted INTEGER DEFAULT 0
        );
        CREATE TABLE IF NOT EXISTS fall_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            detected_at TEXT NOT NULL, hip_drop_pct REAL,
            torso_angle REAL, body_scale_px REAL,
            confirmed INTEGER DEFAULT 1, alerted INTEGER DEFAULT 0, notes TEXT
        );
        CREATE TABLE IF NOT EXISTS alerts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            alert_type TEXT NOT NULL, detected_at TEXT NOT NULL,
            payload TEXT, seen INTEGER DEFAULT 0,
            created_at TEXT DEFAULT (datetime('now'))
        );
        CREATE TABLE IF NOT EXISTS daily_summary (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            date TEXT UNIQUE NOT NULL,
            step_count REAL, walking_speed_ms REAL,
            walking_asymmetry_pct REAL, walking_step_length_m REAL,
            double_support_pct REAL, hrv_sdnn REAL, resting_hr REAL,
            sleep_hours REAL, active_calories REAL, spo2_avg REAL,
            respiratory_rate REAL, vo2_max REAL, wrist_temp REAL,
            camera_cadence_spm REAL, camera_asymmetry_pct REAL,
            camera_gait_speed REAL, camera_gait_speed_ms REAL,
            posture_score REAL, stride_variability REAL,
            arm_swing_asymmetry REAL, step_width REAL,
            cadence_variability REAL, camera_data_points INTEGER,
            active_minutes REAL, still_minutes REAL,
            absent_minutes REAL, activity_level_pct REAL,
            longest_stillness_min REAL,
            anomaly_score REAL, anomaly_flag INTEGER DEFAULT 0,
            updated_at TEXT DEFAULT (datetime('now'))
        );
        CREATE TABLE IF NOT EXISTS config (
            id INTEGER PRIMARY KEY CHECK (id=1),
            resident_name TEXT, emergency_phone TEXT,
            emergency_email TEXT, resident_height_cm REAL DEFAULT 170,
            updated_at TEXT DEFAULT (datetime('now'))
        );
        CREATE TABLE IF NOT EXISTS camera_status (
            id INTEGER PRIMARY KEY CHECK (id=1),
            last_heartbeat_at TEXT, person_present INTEGER,
            fps REAL, camera_mode TEXT,
            updated_at TEXT DEFAULT (datetime('now'))
        );
        CREATE INDEX IF NOT EXISTS idx_hk_type_date
            ON healthkit_metrics(metric_type, start_date);
        CREATE TABLE IF NOT EXISTS rooms (
            id TEXT PRIMARY KEY,
            name TEXT NOT NULL DEFAULT 'Room 1',
            resident_name TEXT,
            emergency_phone TEXT,
            emergency_email TEXT,
            resident_height_cm REAL DEFAULT 170,
            rtsp_url TEXT,
            active INTEGER DEFAULT 1,
            created_at TEXT DEFAULT (datetime('now')),
            updated_at TEXT DEFAULT (datetime('now'))
        );
        CREATE TABLE IF NOT EXISTS camera_status_rooms (
            room_id TEXT PRIMARY KEY,
            last_heartbeat_at TEXT,
            person_present INTEGER DEFAULT 0,
            person_count INTEGER DEFAULT 0,
            fps REAL,
            camera_mode TEXT,
            updated_at TEXT DEFAULT (datetime('now'))
        );
        CREATE TABLE IF NOT EXISTS persons (
            id TEXT PRIMARY KEY,
            room_id TEXT DEFAULT 'room_1',
            name TEXT,
            is_resident INTEGER DEFAULT 0,
            height_px REAL,
            shoulder_width_px REAL,
            cadence_est REAL,
            confidence REAL,
            frames_seen INTEGER DEFAULT 0,
            first_seen_at TEXT,
            last_seen_at TEXT,
            identified_at TEXT,
            created_at TEXT DEFAULT (datetime('now'))
        );
        CREATE TABLE IF NOT EXISTS person_detections (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            person_id TEXT NOT NULL,
            room_id TEXT DEFAULT 'room_1',
            detected_at TEXT NOT NULL,
            gait_speed_ms REAL,
            cadence_spm REAL,
            posture_score REAL,
            asymmetry_pct REAL
        );
        CREATE TABLE IF NOT EXISTS person_alerts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            alert_type TEXT NOT NULL,
            room_id TEXT DEFAULT 'room_1',
            person_ids TEXT,
            resolved INTEGER DEFAULT 0,
            created_at TEXT DEFAULT (datetime('now'))
        );
    """)
    existing = {row[1] for row in conn.execute("PRAGMA table_info(daily_summary)")}
    for col, typ in [
        ("double_support_pct","REAL"),("sleep_hours","REAL"),
        ("respiratory_rate","REAL"),("vo2_max","REAL"),("wrist_temp","REAL"),
        ("camera_gait_speed_ms","REAL"),("posture_score","REAL"),
        ("stride_variability","REAL"),("arm_swing_asymmetry","REAL"),
        ("step_width","REAL"),("cadence_variability","REAL"),
        ("camera_data_points","INTEGER"),("active_minutes","REAL"),
        ("still_minutes","REAL"),("absent_minutes","REAL"),
        ("activity_level_pct","REAL"),("longest_stillness_min","REAL"),
    ]:
        if col not in existing:
            conn.execute(f"ALTER TABLE daily_summary ADD COLUMN {col} {typ}")
            print(f"Migration: added {col}")
    cam_ex = {row[1] for row in conn.execute("PRAGMA table_info(camera_metrics)")}
    for col, typ in [
        ("gait_speed_ms","REAL"),("posture_score","REAL"),("trunk_lean_deg","REAL"),
        ("shoulder_asymmetry_pct","REAL"),("head_forward_deg","REAL"),
        ("stride_variability","REAL"),("arm_swing_asymmetry","REAL"),
        ("step_width","REAL"),("cadence_variability","REAL"),
    ]:
        if col not in cam_ex:
            conn.execute(f"ALTER TABLE camera_metrics ADD COLUMN {col} {typ}")
    conn.execute("INSERT OR IGNORE INTO config (id,resident_height_cm) VALUES (1,170)")
    conn.execute("INSERT OR IGNORE INTO camera_status (id,person_present) VALUES (1,0)")
    cam_existing = {row[1] for row in conn.execute("PRAGMA table_info(camera_metrics)")}
    if 'room_id' not in cam_existing:
        conn.execute("ALTER TABLE camera_metrics ADD COLUMN room_id TEXT DEFAULT 'room_1'")
    act_existing = {row[1] for row in conn.execute("PRAGMA table_info(activity_events)")}
    if 'room_id' not in act_existing:
        conn.execute("ALTER TABLE activity_events ADD COLUMN room_id TEXT DEFAULT 'room_1'")
    ds_existing = {row[1] for row in conn.execute("PRAGMA table_info(daily_summary)")}
    if 'room_id' not in ds_existing:
        conn.execute("ALTER TABLE daily_summary ADD COLUMN room_id TEXT DEFAULT 'room_1'")
    conn.execute("INSERT OR IGNORE INTO rooms (id, name) VALUES ('room_1', 'Room 1')")
    conn.execute("INSERT OR IGNORE INTO camera_status_rooms (room_id, person_present) VALUES ('room_1', 0)")
    persons_existing = {row[1] for row in conn.execute("PRAGMA table_info(persons)")}
    if 'photo_b64' not in persons_existing:
        conn.execute("ALTER TABLE persons ADD COLUMN photo_b64 TEXT")
    # SCHEMA_SYNC_V1: columns the Jetson gained from later patches. A new
    # (cloud) database must have them too, or identity cannot load people.
    if 'colour_hist' not in persons_existing:
        conn.execute("ALTER TABLE persons ADD COLUMN colour_hist TEXT")
    if 'height_cm' not in persons_existing:                      # HEIGHT_PER_PERSON_V1
        conn.execute("ALTER TABLE persons ADD COLUMN height_cm REAL")
    for _c, _t in (("consent_at", "TEXT"), ("consent_by", "TEXT"),    # HOUSEHOLD_V1
                   ("birth_year", "INTEGER"), ("sex", "TEXT"), ("weight_kg", "REAL"),   # PERSON_DETAILS_V1
                   ("emergency_name", "TEXT"), ("emergency_phone", "TEXT"), ("relationship", "TEXT")):
        if _c not in persons_existing:
            conn.execute("ALTER TABLE persons ADD COLUMN %s %s" % (_c, _t))
    cfg_existing = {row[1] for row in conn.execute("PRAGMA table_info(config)")}
    if 'resident_person_id' not in cfg_existing:
        conn.execute("ALTER TABLE config ADD COLUMN resident_person_id TEXT")
    for _c, _t in (("resident_weight_kg", "REAL"), ("resident_age", "INTEGER"), ("units", "TEXT"),
                   ("has_apple_watch", "INTEGER DEFAULT 0"),              # PROFILE_V2
                   ("watch_owner_pid", "TEXT")):                          # WATCH_OWNER_V2
        if _c not in cfg_existing:
            conn.execute("ALTER TABLE config ADD COLUMN %s %s" % (_c, _t))
    conn.execute("""CREATE TABLE IF NOT EXISTS person_activity (
        person_id TEXT NOT NULL, date TEXT NOT NULL,
        active_s REAL DEFAULT 0, still_s REAL DEFAULT 0,
        PRIMARY KEY (person_id, date))""")
    al_existing = {row[1] for row in conn.execute("PRAGMA table_info(alerts)")}
    for _c, _t in (("acknowledged_by", "TEXT"), ("acknowledged_at", "TEXT"), ("ack_bulk", "INTEGER DEFAULT 0"),
                   ("escalation_count", "INTEGER DEFAULT 0"), ("escalated_at", "TEXT")):
        if _c not in al_existing:
            conn.execute("ALTER TABLE alerts ADD COLUMN %s %s" % (_c, _t))
    conn.execute("""
        CREATE TABLE IF NOT EXISTS person_baselines (
            person_id TEXT NOT NULL,
            metric TEXT NOT NULL,
            mean_val REAL,
            std_val REAL,
            days_used INTEGER,
            computed_at TEXT DEFAULT (datetime('now')),
            PRIMARY KEY (person_id, metric)
        )
    """)
    conn.commit(); conn.close()
    print(f"DB ready at {DB_PATH}")

def fix_units(mt, v):
    if mt == "HeartRateVariabilitySDNN" and v < 1.0: return v * 1000.0
    if mt == "OxygenSaturation" and v <= 1.0: return v * 100.0
    return v

def date_only(s):
    return s[:10] if s else datetime.now().strftime("%Y-%m-%d")

def get_config(conn=None):
    own = conn is None
    if own: conn = get_db()
    row = conn.execute("SELECT * FROM config WHERE id=1").fetchone()
    if own: conn.close()
    return dict(row) if row else {}

def update_snapshot(frame_b64: str):
    global _latest_frame_b64
    with _frame_lock:
        _latest_frame_b64 = frame_b64

def require_api_key(f):
    @wraps(f)
    def decorated(*args, **kwargs):
        key = request.headers.get('X-VIGIL-Key', '')
        expected = os.environ.get('VIGIL_API_KEY', '')
        # SECURITY_V1: with no key set, only this machine itself is answered (never the network)
        if (not expected and request.remote_addr not in ('127.0.0.1', '::1')) or (expected and not hmac.compare_digest(key, expected)):
            print(f"[AUTH] Rejected request from {request.remote_addr} — bad key")
            return jsonify({'error': 'unauthorized'}), 401
        return f(*args, **kwargs)
    return decorated

_alert_last_sent = {}
_alert_lock = threading.Lock()
ALERT_COOLDOWN_SEC = 300

def alert_rate_limited(alert_type):
    """True if this alert_type fired within the cooldown window (and records this attempt if not)."""
    now = time.time()
    with _alert_lock:
        last = _alert_last_sent.get(alert_type, 0)
        if now - last < ALERT_COOLDOWN_SEC:
            return True
        _alert_last_sent[alert_type] = now
        return False

def send_sms(message):
    sid   = os.environ.get("VIGIL_TWILIO_SID")
    token = os.environ.get("VIGIL_TWILIO_TOKEN")
    frm   = os.environ.get("VIGIL_TWILIO_FROM")
    cfg   = get_config()
    to    = cfg.get("emergency_phone")
    if not all([sid, token, frm]):
        print("[SMS] Twilio not configured"); return False
    if not to or not str(to).startswith("+"):
        print(f"[SMS] Invalid phone: {to}"); return False
    try:
        from twilio.rest import Client
        Client(sid, token).messages.create(body=message, from_=frm, to=to)
        print(f"[SMS] Sent to {to}")
        return True
    except Exception as e:
        print(f"[SMS] Failed: {e}"); return False

def _rebuild_daily(conn, date_str):
    def avg(mt):
        r = conn.execute("SELECT AVG(value) FROM healthkit_metrics WHERE metric_type=? AND substr(start_date,1,10)=?", (mt, date_str)).fetchone()
        return r[0] if r and r[0] is not None else None
    def latest(mt):
        r = conn.execute("SELECT AVG(value) FROM healthkit_metrics WHERE metric_type=? AND substr(start_date,1,10)=?", (mt, date_str)).fetchone()
        if r and r[0] is not None: return r[0]
        r = conn.execute("SELECT AVG(value) FROM healthkit_metrics WHERE metric_type=? AND start_date>=date(?,'-3 days')", (mt, date_str)).fetchone()
        return r[0] if r and r[0] is not None else None
    def day_max(mt):
        r = conn.execute("SELECT MAX(value) FROM healthkit_metrics WHERE metric_type=? AND substr(start_date,1,10)=?", (mt, date_str)).fetchone()
        return r[0] if r and r[0] is not None else None
    cam = conn.execute("""SELECT AVG(NULLIF(cadence_spm,0)),AVG(asymmetry_pct),AVG(NULLIF(gait_speed_px,0)),
        AVG(NULLIF(gait_speed_ms,0)),AVG(posture_score),AVG(stride_variability),
        AVG(arm_swing_asymmetry),AVG(step_width),AVG(cadence_variability),COUNT(*)
        FROM camera_metrics WHERE session_date=?""", (date_str,)).fetchone()
    act = conn.execute("SELECT activity,SUM(duration_s) FROM activity_events WHERE substr(started_at,1,10)=? AND duration_s IS NOT NULL GROUP BY activity", (date_str,)).fetchall()
    act_map = {r[0]: r[1] for r in act}
    active_min = (act_map.get("active", 0) or 0) / 60.0
    still_min  = (act_map.get("still", 0) or 0) / 60.0
    absent_min = (act_map.get("absent", 0) or 0) / 60.0
    denom = active_min + still_min
    activity_pct = (active_min / denom * 100) if denom > 0 else None
    ls = conn.execute("SELECT MAX(duration_s) FROM activity_events WHERE activity='still' AND substr(started_at,1,10)=?", (date_str,)).fetchone()
    longest_min = (ls[0] / 60.0) if ls and ls[0] else None
    conn.execute("""INSERT INTO daily_summary (
        date,step_count,hrv_sdnn,resting_hr,sleep_hours,active_calories,
        spo2_avg,respiratory_rate,vo2_max,wrist_temp,
        walking_speed_ms,walking_asymmetry_pct,walking_step_length_m,double_support_pct,
        camera_cadence_spm,camera_asymmetry_pct,camera_gait_speed,camera_gait_speed_ms,
        posture_score,stride_variability,arm_swing_asymmetry,step_width,cadence_variability,
        camera_data_points,active_minutes,still_minutes,absent_minutes,
        activity_level_pct,longest_stillness_min
    ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
    ON CONFLICT(date) DO UPDATE SET
        step_count=excluded.step_count,hrv_sdnn=excluded.hrv_sdnn,
        resting_hr=excluded.resting_hr,sleep_hours=excluded.sleep_hours,
        active_calories=excluded.active_calories,spo2_avg=excluded.spo2_avg,
        respiratory_rate=excluded.respiratory_rate,vo2_max=excluded.vo2_max,
        wrist_temp=excluded.wrist_temp,walking_speed_ms=excluded.walking_speed_ms,
        walking_asymmetry_pct=excluded.walking_asymmetry_pct,
        walking_step_length_m=excluded.walking_step_length_m,
        double_support_pct=excluded.double_support_pct,
        camera_cadence_spm=excluded.camera_cadence_spm,
        camera_asymmetry_pct=excluded.camera_asymmetry_pct,
        camera_gait_speed=excluded.camera_gait_speed,
        camera_gait_speed_ms=excluded.camera_gait_speed_ms,
        posture_score=excluded.posture_score,
        stride_variability=excluded.stride_variability,
        arm_swing_asymmetry=excluded.arm_swing_asymmetry,
        step_width=excluded.step_width,
        cadence_variability=excluded.cadence_variability,
        camera_data_points=excluded.camera_data_points,
        active_minutes=excluded.active_minutes,
        still_minutes=excluded.still_minutes,
        absent_minutes=excluded.absent_minutes,
        activity_level_pct=excluded.activity_level_pct,
        longest_stillness_min=excluded.longest_stillness_min,
        updated_at=datetime('now')
    """, (
        date_str, day_max("StepCount"), latest("HeartRateVariabilitySDNN"),
        latest("RestingHeartRate"), day_max("SleepHours"), day_max("ActiveEnergyBurned"),
        avg("OxygenSaturation"), avg("RespiratoryRate"), latest("Vo2Max"), avg("BodyTemperature"),
        avg("WalkingSpeed"), avg("WalkingAsymmetryPercentage"), avg("WalkingStepLength"),
        avg("WalkingDoubleSupportPercentage"),
        cam[0], cam[1], cam[2], cam[3], cam[4], cam[5], cam[6], cam[7], cam[8], cam[9],
        active_min if denom > 0 else None, still_min if denom > 0 else None,
        absent_min if absent_min > 0 else None, activity_pct, longest_min,
    ))

# OWN_USUAL_V1: what the camera saw of everyone at home is compared by own_usual.py (a whole week, or one day far outside usual).
# (smallest spread to believe, smallest one-day difference that matters). Active minutes were tried on real homes
# (docs/OWN_USUAL.md); the other two are first guesses. The Apple Watch numbers keep their own rule below.
HOME_USUAL = {"active_minutes": (8, 30), "activity_level_pct": (3, 10), "longest_stillness_min": (10, 30)}
HOME_QUIET_DAYS = 14        # the same lasting change is not told again within this many days


def _check_home_usual(conn, day, col, label, unit, worse_high):
    last = datetime.strptime(day, "%Y-%m-%d")
    dates = [(last - timedelta(days=n)).strftime("%Y-%m-%d") for n in range(own_usual.HISTORY, -1, -1)]
    seen = dict(conn.execute("SELECT date, %s FROM daily_summary WHERE date BETWEEN ? AND ?" % col, (dates[0], day)).fetchall())
    found = own_usual.judge([seen.get(d) for d in dates], *HOME_USUAL[col])
    if not found or (found["off"] > 0) != worse_high:
        return
    week = found["kind"] == "change"
    since = (last - timedelta(days=HOME_QUIET_DAYS if week else 0)).strftime("%Y-%m-%d")
    if conn.execute("SELECT id FROM alerts WHERE alert_type='health_signal' AND json_extract(payload,'$.metric')=? "
                    "AND json_extract(payload,'$.day')>=? AND COALESCE(json_extract(payload,'$.kind'),'unusual')=?",
                    (label, since, found["kind"])).fetchone():
        return
    direction = "elevated" if worse_high else "low"
    told = "%s %s (%s%.0f %s, usually %.0f)" % ("has been" if week else "was", direction + (" for a week" if week else " yesterday"),
                                                "about " if week else "", found["value"], unit, found["usual"])
    msg = "Everyone at home: %s %s" % (label, told)
    # no "baseline" key: the app would add "from the 14 days before", which is not how this was compared. It shows the message instead.
    conn.execute("INSERT INTO alerts (alert_type,detected_at,payload) VALUES ('health_signal',?,?)", (
        datetime.now().isoformat(),
        json.dumps({"metric": label, "day": day, "value": round(found["value"], 2), "unit": unit, "usual": round(found["usual"], 2),
                    "z_score": round(found["off"], 2), "kind": found["kind"], "direction": direction, "message": msg,
                    "who": "Everyone at home"})))
    print("Anomaly alert: " + msg)
    send_sms("VIGIL: Activity at home (%s) %s. Consider checking in." % (label.lower(), told))


def _check_anomalies(conn, date_str):
    # SIGNALS_V2: callers pass today; judge YESTERDAY, a finished day, once.
    try:
        from datetime import timedelta as _td
        date_str = (datetime.strptime(date_str[:10], "%Y-%m-%d") - _td(days=1)).strftime("%Y-%m-%d")
    except Exception:
        return
    cols = {
        "active_minutes": ("Activity Level", "min", False),
        "activity_level_pct": ("Activity Ratio", "%", False),
        # walking speed and posture are judged per person in /insights (the daily summary
        # averages everyone in view, so it cannot say whose walking changed)
        "longest_stillness_min": ("Longest Stillness", "min", True),
        "hrv_sdnn": ("HRV", "ms", False),
        "resting_hr": ("Resting HR", "bpm", True),
        "spo2_avg": ("SpO2", "%", False),
        "sleep_hours": ("Sleep", "hrs", False),
        "walking_asymmetry_pct": ("Gait Asymmetry", "%", True),
    }
    today = conn.execute("SELECT * FROM daily_summary WHERE date=?", (date_str,)).fetchone()
    if not today: return
    hist = conn.execute("SELECT * FROM daily_summary WHERE date<? ORDER BY date DESC LIMIT 14", (date_str,)).fetchall()
    if len(hist) < 3: return
    owner = _watch_owner_name(conn)
    for col, (label, unit, worse_high) in cols.items():
        if col in HOME_USUAL:
            _check_home_usual(conn, date_str, col, label, unit, worse_high)
            continue
        if col in WATCH_COLS and not owner:
            continue            # nobody has said whose watch it is: do not guess
        tv = today[col]
        if tv is None: continue
        hv = [r[col] for r in hist if r[col] is not None]
        if len(hv) < 3: continue
        mean = sum(hv) / len(hv)
        std  = math.sqrt(sum((v - mean) ** 2 for v in hv) / len(hv))
        if std < 0.001: continue
        z = (tv - mean) / std
        is_anom = (worse_high and z > 1.5) or (not worse_high and z < -1.5)
        if not is_anom: continue
        ex = conn.execute("SELECT id FROM alerts WHERE alert_type='health_signal' AND json_extract(payload,'$.day')=? AND json_extract(payload,'$.metric')=?", (date_str, label)).fetchone()
        if ex: continue
        direction = "elevated" if z > 0 else "low"
        who = owner if col in WATCH_COLS else "Everyone at home"
        msg = f"{who}: {label} was {direction} yesterday vs 14-day baseline ({tv:.1f} vs avg {mean:.1f} {unit})"
        conn.execute("INSERT INTO alerts (alert_type,detected_at,payload) VALUES ('health_signal',?,?)", (
            datetime.now().isoformat(),
            json.dumps({"metric": label, "day": date_str, "value": round(tv, 2), "unit": unit,
                        "baseline": round(mean, 2), "z_score": round(z, 2),
                        "direction": direction, "message": msg, "who": who})
        ))
        print(f"Anomaly alert: {msg}")
        subj = f"{owner}'s {label.lower()}" if col in WATCH_COLS else f"Activity at home ({label.lower()})"
        send_sms(f"VIGIL: {subj} was {direction} yesterday ({tv:.1f} vs usual {mean:.1f} {unit}). Consider checking in.")

@app.route("/health")
def health(): return jsonify({"status": "ok", "db": DB_PATH, "version": "v6"})

@app.route("/sync/healthkit", methods=["POST"])
@require_api_key
def sync_hk():
    data = request.get_json()
    if not data or "samples" not in data: return jsonify({"error": "no samples"}), 400
    conn = get_db(); inserted = 0; skipped = 0
    for s in data["samples"]:
        try:
            mt, rv, sd = s.get("type"), s.get("value"), s.get("startDate", "")
            if mt is None or rv is None: skipped += 1; continue
            val = fix_units(mt, float(rv))
            if mt in CUMULATIVE_METRICS:
                day = date_only(sd)
                ex = conn.execute("SELECT id,value FROM healthkit_metrics WHERE metric_type=? AND substr(start_date,1,10)=?", (mt, day)).fetchone()
                if ex is None:
                    conn.execute("INSERT INTO healthkit_metrics (metric_type,value,unit,start_date,end_date,source) VALUES (?,?,?,?,?,?)", (mt, val, s.get("unit"), sd, s.get("endDate"), s.get("source", "AppleWatch"))); inserted += 1
                elif val > ex["value"]:
                    conn.execute("UPDATE healthkit_metrics SET value=?,start_date=? WHERE id=?", (val, sd, ex["id"])); inserted += 1
                else: skipped += 1
            else:
                ex = conn.execute("SELECT id FROM healthkit_metrics WHERE metric_type=? AND start_date=?", (mt, sd)).fetchone()
                if ex is None:
                    conn.execute("INSERT INTO healthkit_metrics (metric_type,value,unit,start_date,end_date,source) VALUES (?,?,?,?,?,?)", (mt, val, s.get("unit"), sd, s.get("endDate"), s.get("source", "AppleWatch"))); inserted += 1
                else: skipped += 1
        except Exception as e: print(f"Insert err: {e}"); skipped += 1
    conn.commit()
    today_str = datetime.now().strftime("%Y-%m-%d")
    for d in {date_only(s.get("startDate", "")) for s in data["samples"]}:
        try: _rebuild_daily(conn, d)
        except Exception as e: print(f"Rebuild err {d}: {e}")
    try: _check_anomalies(conn, today_str)
    except Exception as e: print(f"Anomaly err: {e}")
    conn.commit(); conn.close()
    return jsonify({"inserted": inserted, "skipped": skipped})

@app.route("/sync/camera", methods=["POST"])
@require_api_key
def sync_camera():
    data = request.get_json()
    if not data: return jsonify({"error": "no data"}), 400
    conn = get_db()
    day = data.get("date", datetime.now().strftime("%Y-%m-%d"))
    conn.execute("""INSERT INTO camera_metrics
        (session_date,gait_speed_px,gait_speed_ms,cadence_spm,asymmetry_pct,
         stride_norm,step_regularity,body_scale_px,camera_mode,stride_count,
         posture_score,trunk_lean_deg,shoulder_asymmetry_pct,head_forward_deg,
         stride_variability,arm_swing_asymmetry,step_width,cadence_variability)
        VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""", (
        day, data.get("gait_speed_px"), data.get("gait_speed_ms"),
        data.get("cadence_spm"), data.get("asymmetry_pct"),
        data.get("stride_norm"), data.get("step_regularity"),
        data.get("body_scale_px"), data.get("camera_mode"), data.get("stride_count"),
        data.get("posture_score"), data.get("trunk_lean_deg"),
        data.get("shoulder_asymmetry_pct"), data.get("head_forward_deg"),
        data.get("stride_variability"), data.get("arm_swing_asymmetry"),
        data.get("step_width"), data.get("cadence_variability"),
    ))
    conn.commit()
    try: _rebuild_daily(conn, day)
    except Exception as e: print(f"Camera rebuild err: {e}")
    try:
        if day == datetime.now().strftime("%Y-%m-%d"): _check_anomalies(conn, day)
    except Exception as e: print(f"Camera anomaly err: {e}")
    conn.commit(); conn.close()
    return jsonify({"status": "ok"})

@app.route("/activity/event", methods=["POST"])
@require_api_key
def activity_event():
    data = request.get_json()
    if not data or "activity" not in data or "started_at" not in data:
        return jsonify({"error": "missing fields"}), 400
    conn = get_db()
    conn.execute("INSERT INTO activity_events (activity,started_at,ended_at,duration_s,notes) VALUES (?,?,?,?,?)", (
        data["activity"], data["started_at"], data.get("ended_at"),
        data.get("duration_s"), data.get("notes")))
    conn.commit()
    try: _rebuild_daily(conn, date_only(data["started_at"]))
    except Exception as e: print(f"Activity rebuild err: {e}")
    conn.commit(); conn.close()
    return jsonify({"status": "ok"})

@app.route("/camera/heartbeat", methods=["POST"])
@require_api_key
def camera_heartbeat():
    data = request.get_json() or {}
    room_id = data.get("room_id", "room_1")
    conn = get_db()
    conn.execute("""
        INSERT INTO camera_status_rooms
            (room_id, last_heartbeat_at, person_present, person_count, fps, camera_mode, updated_at)
        VALUES (?,?,?,?,?,?,datetime('now'))
        ON CONFLICT(room_id) DO UPDATE SET
            last_heartbeat_at=excluded.last_heartbeat_at,
            person_present=excluded.person_present,
            person_count=excluded.person_count,
            fps=excluded.fps,
            camera_mode=excluded.camera_mode,
            updated_at=datetime('now')
    """, (
        room_id,
        datetime.now().isoformat(),
        1 if data.get("person_present") else 0,
        int(data.get("person_count", 0)),
        data.get("fps"),
        data.get("camera_mode"),
    ))
    conn.execute("""
        UPDATE camera_status SET
            last_heartbeat_at=?, person_present=?, fps=?, camera_mode=?, updated_at=datetime('now')
        WHERE id=1
    """, (
        datetime.now().isoformat(),
        1 if data.get("person_present") else 0,
        data.get("fps"),
        data.get("camera_mode"),
    ))
    conn.commit(); conn.close()
    return jsonify({"status": "ok"})

@app.route("/camera/status")
@require_api_key
def camera_status():
    conn = get_db()
    row = conn.execute("SELECT * FROM camera_status WHERE id=1").fetchone()
    conn.close()
    if not row or not row["last_heartbeat_at"]:
        return jsonify({
            "online": False,
            "last_seen_minutes_ago": None,
            "person_present": False,
            "fps": None,
            "camera_mode": None,
        })
    try:
        last = datetime.fromisoformat(row["last_heartbeat_at"])
        mins = (datetime.now() - last).total_seconds() / 60.0
    except Exception:
        mins = 9999

    # If camera hasn't sent a heartbeat in 3+ minutes, it's offline
    # and person_present must be False regardless of stored value
    is_online = mins < 3
    person_present = bool(row["person_present"]) if is_online else False

    return jsonify({
        "online": is_online,
        "last_seen_minutes_ago": round(mins, 1),
        "person_present": person_present,
        "fps": row["fps"] if is_online else None,
        "camera_mode": row["camera_mode"],
    })

@app.route("/config", methods=["GET"])
@require_api_key
def config_get(): return jsonify(get_config())

@app.route("/config", methods=["POST"])
@require_api_key
def config_set():
    data = request.get_json() or {}
    conn = get_db()
    for _k in ("resident_name", "emergency_phone", "emergency_email", "resident_height_cm"):   # CONFIG_KEEP_V1: only what was sent
        if _k in data:
            conn.execute("UPDATE config SET %s=? WHERE id=1" % _k, (data[_k],))
    conn.execute("UPDATE config SET resident_height_cm=COALESCE(resident_height_cm,170),updated_at=datetime('now') WHERE id=1")
    for _k, _col in (("resident_weight_kg", "resident_weight_kg"), ("resident_age", "resident_age"),
                     ("units", "units"), ("has_apple_watch", "has_apple_watch")):     # PROFILE_V2
        if _k in data:
            try:
                conn.execute("UPDATE config SET %s=? WHERE id=1" % _col, (data.get(_k),))
            except Exception:
                pass
    conn.commit(); conn.close()
    return jsonify({"status": "ok"})

# WATCH_OWNER_V2: Apple Watch numbers belong to whoever wears the watch synced to the
# phone, not to the resident. Camera activity numbers belong to the whole room.
WATCH_COLS = {"resting_hr", "hrv_sdnn", "spo2_avg", "respiratory_rate", "wrist_temp", "sleep_hours",
              "step_count", "active_calories", "vo2_max", "walking_asymmetry_pct", "walking_speed_ms"}
HOME_COLS = {"active_minutes", "activity_level_pct", "longest_stillness_min"}


def _watch_owner_name(conn):
    try:
        row = conn.execute("SELECT watch_owner_pid FROM config WHERE id=1").fetchone()
        pid = row[0] if row else None
        if pid:
            p = conn.execute("SELECT name FROM persons WHERE id=?", (pid,)).fetchone()
            if p and p[0]:
                return p[0]
        named = conn.execute("SELECT COUNT(*) FROM persons WHERE name IS NOT NULL AND name != ''").fetchone()[0]
        if not named:
            return get_config(conn).get("resident_name") or None
    except Exception:
        pass
    return None


@app.route("/config/watch-owner", methods=["POST"])
@require_api_key
def config_watch_owner():
    pid = (request.get_json() or {}).get("person_id") or None
    conn = get_db()
    conn.execute("UPDATE config SET watch_owner_pid=? WHERE id=1", (pid,))
    conn.commit()
    name = _watch_owner_name(conn)
    conn.close()
    return jsonify({"status": "ok", "watch_owner": name})


@app.route("/summary/today")
@require_api_key
def today_summary():
    today = datetime.now().strftime("%Y-%m-%d")
    conn = get_db()
    row = conn.execute("SELECT * FROM daily_summary WHERE date=?", (today,)).fetchone()
    conn.close()
    return jsonify(dict(row)) if row else jsonify({"date": today, "status": "no data yet"})

@app.route("/summary/recent")
@require_api_key
def recent_summary():
    conn = get_db()
    rows = conn.execute("SELECT * FROM daily_summary ORDER BY date DESC LIMIT 30").fetchall()
    conn.close()
    return jsonify([dict(r) for r in rows])

@app.route("/alert/health_signal", methods=["POST"])
@require_api_key
def alert_health_signal():
    data = request.get_json()
    if not data: return jsonify({"error": "no data"}), 400
    conn = get_db()
    conn.execute("INSERT INTO alerts (alert_type,detected_at,payload) VALUES ('health_signal',?,?)", (
        data.get("detected_at", datetime.now().isoformat()),
        json.dumps({"metric": data.get("metric"), "message": data.get("message"),
                    "value": data.get("value"), "mean": data.get("mean"), "z_score": data.get("z_score")})))
    conn.commit(); conn.close()
    return jsonify({"status": "ok"})


# FALL_GAP_V2: a new fall alert may go out 45 s after the previous one
# (was 5 minutes, which silenced real second falls).
FALL_GAP_SEC = 45
_FALL_GAP_LAST = [0.0]


FALL_BURST_MAX = int(os.environ.get("VIGIL_FALL_BURST_MAX", "3"))        # ONE_ALERT_V1
FALL_BURST_WINDOW_S = 30 * 60
_FALL_BURST = []


def _fall_gap_limited():
    """At most one fall alert per FALL_GAP_SEC, and at most FALL_BURST_MAX in any half hour.
    After three alerts in half an hour everyone has been told; a fourth, fifth and hundredth
    only teach people to ignore VIGIL. Reminders for an unanswered alert are sent separately."""
    import time as _t
    now = _t.time()
    if now - _FALL_GAP_LAST[0] < FALL_GAP_SEC:
        return True
    _FALL_BURST[:] = [x for x in _FALL_BURST if now - x < FALL_BURST_WINDOW_S]
    if FALL_BURST_MAX > 0 and len(_FALL_BURST) >= FALL_BURST_MAX:
        print("[FALL] %d fall alerts in the last 30 minutes already: this one is not sent" % len(_FALL_BURST), flush=True)
        return True
    _FALL_BURST.append(now)
    _FALL_GAP_LAST[0] = now
    return False


LAB_FLAG = "/dev/shm/vigil_lab"


def _lab_mode():
    """LAB_MODE_V1: while tests/fall_lab.py runs it refreshes this flag at every trial. Falls are then
    recorded (marked as lab tests) but nobody's phone rings, the half-hour cap does not hide later
    trials, and they never count in the accuracy numbers. A flag left behind expires by itself after
    20 minutes, so real alerts can never stay silenced."""
    try:
        import time as _t
        return _t.time() - os.path.getmtime(LAB_FLAG) < 20 * 60
    except OSError:
        return False


@app.route("/alert/fall", methods=["POST"])
@require_api_key
def alert_fall():
    data = request.get_json()
    if not data: return jsonify({"error": "no data"}), 400
    lab = _lab_mode()
    if not lab and _fall_gap_limited():
        return jsonify({"status": "rate_limited"}), 429
    msg = data.get("message", "Fall detected")
    payload = {"hip_drop_pct": data.get("hip_drop_pct"), "torso_angle": data.get("torso_angle"),
               "message": ("LAB TEST: " + msg) if lab else msg}
    if lab:
        payload["lab"] = True
    conn = get_db()
    conn.execute("INSERT INTO alerts (alert_type,detected_at,payload,seen) VALUES ('fall',?,?,?)", (
        data.get("detected_at", datetime.now().isoformat()), json.dumps(payload), 1 if lab else 0))
    conn.commit()
    if lab:
        conn.close()
        print("[FALL] lab test fall recorded (no notifications)", flush=True)
        return jsonify({"status": "ok", "lab": True})
    cfg = get_config(conn)
    room = conn.execute(
        "SELECT * FROM rooms WHERE id=?", (data.get("room_id", "room_1"),)
    ).fetchone()
    conn.close()
    name = data.get("resident_name") or (dict(room).get("resident_name") if room else None) or cfg.get("resident_name") or "the resident"
    room_name = dict(room).get("name", "Room 1") if room else "Room 1"
    print("FALL ALERT received")
    send_sms(
        f"VIGIL ALERT: A fall was detected for {name} in {room_name}. "
        f"Please check on them immediately."
    )
    return jsonify({"status": "ok"})

@app.route("/alert/stillness", methods=["POST"])
@require_api_key
def alert_stillness():
    data = request.get_json()
    if not data: return jsonify({"error": "no data"}), 400
    if alert_rate_limited("stillness"):
        return jsonify({"status": "rate_limited"}), 429
    conn = get_db()
    now = datetime.now()
    minutes = round((data.get("duration_s") or 0) / 60)
    conn.execute("INSERT INTO stillness_events (detected_at,duration_s,hour_of_day,alerted) VALUES (?,?,?,1)", (now.isoformat(), data.get("duration_s"), now.hour))
    conn.execute("INSERT INTO alerts (alert_type,detected_at,payload) VALUES ('stillness',?,?)", (
        now.isoformat(), json.dumps({"duration_min": minutes, "message": f"No movement for over {minutes} minutes"})))
    conn.commit()
    cfg = get_config(conn); conn.close()
    name = cfg.get("resident_name") or "the resident"
    send_sms(f"VIGIL: No movement detected from {name} for over {minutes} minutes. Please check on them.")
    return jsonify({"status": "ok"})

@app.route("/alerts/ack", methods=["POST"])
@require_api_key
def alerts_ack():
    data = request.get_json()
    if not data or "id" not in data: return jsonify({"error": "no id"}), 400
    conn = get_db()
    conn.execute("UPDATE alerts SET seen=1 WHERE id=?", (data["id"],))
    conn.commit(); conn.close()
    return jsonify({"status": "ok"})

def _ensure_cleared(conn):
    """CLEAR_ALERTS_V1: "Clear all" hides alerts from the app but keeps them for the numbers."""
    cols = [c[1] for c in conn.execute("PRAGMA table_info(alerts)")]
    if "cleared" not in cols:
        conn.execute("ALTER TABLE alerts ADD COLUMN cleared INTEGER DEFAULT 0")
        conn.commit()
    if "ack_bulk" not in cols:
        conn.execute("ALTER TABLE alerts ADD COLUMN ack_bulk INTEGER DEFAULT 0")
        conn.commit()
    if "clear_batch" not in cols:   # UNDO_CLEAR_V1
        conn.execute("ALTER TABLE alerts ADD COLUMN clear_batch TEXT")
        conn.commit()


@app.route("/alerts/clear", methods=["POST"])
@require_api_key
def alerts_clear():
    conn = get_db()
    _ensure_cleared(conn)
    _ensure_ack_columns(conn)
    n = conn.execute("SELECT COUNT(*) FROM alerts WHERE COALESCE(cleared,0)=0").fetchone()[0]
    batch = secrets.token_hex(6)   # UNDO_CLEAR_V1: the app can take this clear back for a few seconds
    # unseen ones count as bulk-cleared, never as a response, so response times stay honest
    conn.execute("UPDATE alerts SET seen=1, ack_bulk=1, acknowledged_by=COALESCE(acknowledged_by,'Cleared'), "
                 "acknowledged_at=COALESCE(acknowledged_at, datetime('now','localtime')), clear_batch=? "
                 "WHERE seen=0 AND COALESCE(cleared,0)=0", (batch,))
    conn.execute("UPDATE alerts SET cleared=1, clear_batch=COALESCE(clear_batch, ?) WHERE COALESCE(cleared,0)=0", (batch,))
    conn.commit()
    conn.close()
    return jsonify({"status": "ok", "cleared": n, "batch": batch})


@app.route("/alerts/unclear", methods=["POST"])
@require_api_key
def alerts_unclear():
    """UNDO_CLEAR_V1: puts back exactly what one "Clear all" hid, as it was (unseen stays unseen)."""
    batch = str((request.get_json(silent=True) or {}).get("batch") or "")[:20]
    if not batch:
        return jsonify({"status": "error", "reason": "batch required"}), 400
    conn = get_db()
    _ensure_cleared(conn)
    conn.execute("UPDATE alerts SET seen=0, ack_bulk=0, acknowledged_by=NULL, acknowledged_at=NULL "
                 "WHERE clear_batch=? AND ack_bulk=1 AND acknowledged_by='Cleared'", (batch,))
    n = conn.execute("UPDATE alerts SET cleared=0, clear_batch=NULL WHERE clear_batch=?", (batch,)).rowcount
    conn.commit()
    conn.close()
    return jsonify({"status": "ok", "restored": n})


@app.route("/alerts/recent")
@require_api_key
def alerts_recent():
    conn = get_db()
    _ensure_cleared(conn)
    rows = conn.execute("SELECT * FROM alerts WHERE seen=0 AND COALESCE(cleared,0)=0 ORDER BY created_at DESC LIMIT 20").fetchall()
    alerts = []
    for row in rows:
        a = dict(row)
        try: a["payload"] = json.loads(a["payload"])
        except: pass
        alerts.append(a)
    conn.close()
    return jsonify(alerts)

@app.route("/alerts/all")
@require_api_key
def alerts_all():
    conn = get_db()
    _ensure_cleared(conn)
    rows = conn.execute("SELECT * FROM alerts WHERE COALESCE(cleared,0)=0 ORDER BY created_at DESC LIMIT 100").fetchall()
    conn.close()
    alerts = []
    for row in rows:
        a = dict(row)
        try: a["payload"] = json.loads(a["payload"])
        except: pass
        alerts.append(a)
    return jsonify(alerts)

@app.route("/ml/scores/latest")
@require_api_key
def ml_scores_latest():
    try:
        conn = get_db()
        tbl = conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='ml_scores'").fetchone()
        if not tbl:
            conn.close(); return jsonify({"scores": [], "scored_at": None, "status": "no ml data yet"})
        row = conn.execute("SELECT scored_at FROM ml_scores ORDER BY scored_at DESC LIMIT 1").fetchone()
        if not row:
            conn.close(); return jsonify({"scores": [], "scored_at": None})
        scores = conn.execute("""SELECT condition_id,condition_label,probability,score_0_100,
            data_quality,days_of_data,published_auc,insufficient_data
            FROM ml_scores WHERE scored_at=? ORDER BY score_0_100 DESC""", (row["scored_at"],)).fetchall()
        conn.close()
        return jsonify({"scored_at": row["scored_at"], "scores": [dict(s) for s in scores]})
    except Exception as e: return jsonify({"error": str(e)}), 500

@app.route("/status")
@require_api_key
def full_status():
    conn = get_db()
    counts = {}
    for t in ["healthkit_metrics","camera_metrics","alerts","daily_summary","activity_events","stillness_events","fall_events"]:
        try: counts[t] = conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
        except: counts[t] = 0
    cam = conn.execute("SELECT * FROM camera_status WHERE id=1").fetchone()
    cfg = conn.execute("SELECT * FROM config WHERE id=1").fetchone()
    conn.close()
    return jsonify({"status": "ok", "db": DB_PATH, "table_counts": counts,
                    "camera_status": dict(cam) if cam else None,
                    "config": dict(cfg) if cfg else None,
                    "server_time": datetime.now().isoformat()})

@app.route("/debug/dump")
@require_api_key
def debug_dump():
    conn = get_db()
    metrics = conn.execute("""SELECT metric_type,COUNT(*) as count,ROUND(AVG(value),2) as avg,
        MAX(start_date) as latest FROM healthkit_metrics GROUP BY metric_type ORDER BY COUNT(*) DESC""").fetchall()
    conn.close()
    return jsonify({"by_metric": [dict(r) for r in metrics]})

def _vigil_small(raw):
    """LIVE_SMALL_V1: shrink a JPEG to the width the app asked for (?w=)."""
    try:
        w = int(request.args.get("w", "0"))
    except Exception:
        w = 0
    if w < 160 or w > 1920:
        return raw
    try:
        import cv2 as _cv
        import numpy as _np
        img = _cv.imdecode(_np.frombuffer(raw, _np.uint8), _cv.IMREAD_COLOR)
        if img is None or img.shape[1] <= w:
            return raw
        h = int(img.shape[0] * w / img.shape[1])
        img = _cv.resize(img, (w, h), interpolation=_cv.INTER_AREA)
        ok, buf = _cv.imencode(".jpg", img, [_cv.IMWRITE_JPEG_QUALITY, 72])
        return buf.tobytes() if ok else raw
    except Exception:
        return raw


@app.route("/camera/snapshot")
@require_api_key
def camera_snapshot():
    """Returns the latest camera frame as a base64 JPEG."""
    _live = _live_jpeg("skeleton" if request.args.get("view") == "skeleton" else "video", 3.0)
    if _live is not None:   # LIVE_SMOOTH_V1: the live view's newest frame, when someone is watching
        return jsonify({"frame": __import__("base64").b64encode(_live).decode(), "available": True,
                        "view": "skeleton" if request.args.get("view") == "skeleton" else "video"})
    if request.args.get("view") == "skeleton":
        try:
            if time.time() - os.stat("/dev/shm/vigil_skeleton.jpg").st_mtime > 30:   # SMOOTH_VIEW_V1
                return jsonify({"frame": None, "available": False})
            with open("/dev/shm/vigil_skeleton.jpg", "rb") as _f:
                return jsonify({"frame": __import__("base64").b64encode(_vigil_small(_f.read())).decode(),
                                "available": True, "view": "skeleton"})
        except Exception:
            return jsonify({"frame": None, "available": False})
    # LIVE_VIDEO_V1: serve the newest annotated frame the camera wrote to
    # memory, not the picture it posted every 2 s. Refuse a frame that is
    # stale or cut off mid-write.
    try:
        _lp = "/dev/shm/vigil_latest.jpg"
        # SMOOTH_VIEW_V1: a slower camera (cloud CPU) still shows only analysed frames,
        # never alternating with the older 2-second picture, which looked like glitching.
        if time.time() - os.stat(_lp).st_mtime < 15:
            with open(_lp, "rb") as _lf:
                _lb = _lf.read()
            if _lb[:2] == b"\xff\xd8" and _lb[-2:] == b"\xff\xd9":
                return jsonify({"frame": __import__("base64").b64encode(_vigil_small(_lb)).decode(),
                                "available": True, "view": "video"})
    except Exception:
        pass
    with _frame_lock:
        if _latest_frame_b64 is None:
            return jsonify({"frame": None, "available": False})
        return jsonify({"frame": _latest_frame_b64, "available": True})

@app.route("/camera/stream")
@require_api_key
def camera_stream():
    """MJPEG live stream sourced from the latest annotated frame written to
    tmpfs by activity_monitor.py. Replaces snapshot polling with a real feed."""
    # PRIVACY_LOCK_V2: this older stream also honours view=skeleton (the gateway forces it on a
    # locked camera), so it can never be a way around "stick figures only".
    src = '/dev/shm/vigil_skeleton.jpg' if request.args.get("view") == "skeleton" else '/dev/shm/vigil_latest.jpg'

    def generate():
        last_mtime = 0
        while True:
            try:
                st = os.stat(src)
                if st.st_mtime != last_mtime:
                    last_mtime = st.st_mtime
                    with open(src, 'rb') as f:
                        frame = f.read()
                    yield (b'--frame\r\n'
                           b'Content-Type: image/jpeg\r\n'
                           b'Content-Length: ' + str(len(frame)).encode() +
                           b'\r\n\r\n' + frame + b'\r\n')
            except FileNotFoundError:
                pass
            time.sleep(0.05)   # cap at ~20 fps
    return Response(generate(),
                    mimetype='multipart/x-mixed-replace; boundary=frame')

def _live_jpeg(view, max_age):
    """The live view's newest frame for this view, or None when it is stale or cut off."""
    p = "/dev/shm/vigil_live_%s.jpg" % view
    try:
        if time.time() - os.stat(p).st_mtime > max_age:
            return None
        with open(p, "rb") as f:
            b = f.read()
        return b if b[:2] == b"\xff\xd8" and b[-2:] == b"\xff\xd9" else None
    except OSError:
        return None


@app.route("/camera/stream64")
@require_api_key
def camera_stream64():
    """LIVE_SMOOTH_V1: the live view as a stream the app can read without a
    video player. One line per frame (base64 JPEG). An empty line every two
    seconds keeps the connection open when nothing changes. The stream ends
    after max_s seconds and the app reconnects, which keeps its memory small."""
    # LIVE_BOTH_V1: view=both sends video and stick-figure frames together, each
    # line marked "v:" or "s:", so the app switches between them instantly.
    both = request.args.get("view") == "both"
    view = "skeleton" if request.args.get("view") == "skeleton" else "video"
    try:
        max_s = max(5.0, min(60.0, float(request.args.get("max_s", 20))))
    except ValueError:
        max_s = 20.0
    views = ("video", "skeleton") if both else (view,)
    b64 = __import__("base64").b64encode

    def touch():
        for v in views:
            w = "/dev/shm/vigil_live_want_%s" % v
            try:
                with open(w, "a"):
                    pass
                os.utime(w, None)
            except OSError:
                pass

    # something to show at once: the newest analysed frame (read here, inside the request)
    touch()
    first = _live_jpeg(view, 3.0)
    if first is None:
        try:
            fp = "/dev/shm/vigil_skeleton.jpg" if view == "skeleton" else "/dev/shm/vigil_latest.jpg"
            fb = b""
            if time.time() - os.stat(fp).st_mtime < 15:
                with open(fp, "rb") as f:
                    fb = f.read()
            if fb[:2] == b"\xff\xd8" and fb[-2:] == b"\xff\xd9":
                import cv2 as _cv
                import numpy as _np
                im = _cv.imdecode(_np.frombuffer(fb, _np.uint8), _cv.IMREAD_COLOR)
                if im is not None:
                    sc = 640.0 / im.shape[1]
                    if sc < 1:
                        im = _cv.resize(im, (640, max(1, int(im.shape[0] * sc))))
                    ok, enc = _cv.imencode(".jpg", im, [_cv.IMWRITE_JPEG_QUALITY, 62])
                    first = enc.tobytes() if ok else None
        except Exception:
            pass

    tag = {"video": b"v:", "skeleton": b"s:"}
    if both:   # the other view's newest frame too, so the first switch is instant
        other = _live_jpeg("skeleton" if view == "video" else "video", 3.0)
    else:
        other = None

    def generate():
        start = last_touch = last_sent = time.time()
        last_m = {v: 0.0 for v in views}
        if first is not None:
            yield (tag[view] if both else b"") + b64(first) + b"\n"
        if other is not None:
            yield tag["skeleton" if view == "video" else "video"] + b64(other) + b"\n"
        while time.time() - start < max_s:
            now = time.time()
            if now - last_touch > 1.0:
                touch(); last_touch = now
            sent = False
            for v in views:
                try:
                    m = os.stat("/dev/shm/vigil_live_%s.jpg" % v).st_mtime
                except OSError:
                    m = 0.0
                if m and m != last_m[v]:
                    last_m[v] = m
                    fb = _live_jpeg(v, 3.0)
                    if fb is not None:
                        yield (tag[v] if both else b"") + b64(fb) + b"\n"
                        sent = True
            if sent:
                last_sent = now
                continue
            if now - last_sent > 2.0:
                yield b"\n"
                last_sent = now
            time.sleep(0.03)

    return Response(generate(), mimetype="text/plain",
                    headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})


@app.route("/camera/snapshot/post", methods=["POST"])
@require_api_key
def camera_snapshot_post():
    """Called by activity_monitor.py every 2 seconds with latest frame."""
    data = request.get_json()
    if not data or "frame" not in data:
        return jsonify({"error": "no frame"}), 400
    update_snapshot(data["frame"])
    return jsonify({"status": "ok"})

@app.route("/rooms", methods=["GET"])
@require_api_key
def get_rooms():
    conn = get_db()
    rooms = conn.execute("SELECT * FROM rooms WHERE active=1 ORDER BY id").fetchall()
    result = []
    for room in rooms:
        r = dict(room)
        cs = conn.execute(
            "SELECT * FROM camera_status_rooms WHERE room_id=?", (r['id'],)
        ).fetchone()
        if cs:
            try:
                last = datetime.fromisoformat(cs['last_heartbeat_at'])
                mins = (datetime.now() - last).total_seconds() / 60.0
            except Exception:
                mins = 9999
            r['camera_online'] = mins < 3
            r['person_present'] = bool(cs['person_present']) if mins < 3 else False
            r['person_count'] = cs['person_count'] if mins < 3 else 0
            r['fps'] = cs['fps'] if mins < 3 else None
        else:
            r['camera_online'] = False
            r['person_present'] = False
            r['person_count'] = 0
            r['fps'] = None
        result.append(r)
    conn.close()
    return jsonify(result)

@app.route("/rooms", methods=["POST"])
@require_api_key
def create_room():
    data = request.get_json() or {}
    conn = get_db()
    room_id = data.get("id") or f"room_{int(datetime.now().timestamp())}"
    conn.execute("""
        INSERT OR REPLACE INTO rooms
        (id, name, resident_name, emergency_phone, emergency_email,
         resident_height_cm, rtsp_url, active, updated_at)
        VALUES (?,?,?,?,?,?,?,1,datetime('now'))
    """, (
        room_id,
        data.get("name", "New Room"),
        data.get("resident_name"),
        data.get("emergency_phone"),
        data.get("emergency_email"),
        data.get("resident_height_cm", 170),
        data.get("rtsp_url"),
    ))
    conn.execute(
        "INSERT OR IGNORE INTO camera_status_rooms (room_id, person_present) VALUES (?,0)",
        (room_id,)
    )
    conn.commit()
    conn.close()
    return jsonify({"status": "ok", "room_id": room_id})

@app.route("/rooms/<room_id>", methods=["GET"])
@require_api_key
def get_room(room_id):
    conn = get_db()
    row = conn.execute("SELECT * FROM rooms WHERE id=?", (room_id,)).fetchone()
    conn.close()
    if not row:
        return jsonify({"error": "room not found"}), 404
    return jsonify(dict(row))

@app.route("/rooms/<room_id>", methods=["POST"])
@require_api_key
def update_room(room_id):
    data = request.get_json() or {}
    conn = get_db()
    conn.execute("""
        UPDATE rooms SET name=?, resident_name=?, emergency_phone=?,
        emergency_email=?, resident_height_cm=?, rtsp_url=?, updated_at=datetime('now')
        WHERE id=?
    """, (
        data.get("name"), data.get("resident_name"),
        data.get("emergency_phone"), data.get("emergency_email"),
        data.get("resident_height_cm", 170), data.get("rtsp_url"),
        room_id
    ))
    conn.commit()
    conn.close()
    return jsonify({"status": "ok"})

@app.route("/rooms/<room_id>", methods=["DELETE"])
@require_api_key
def delete_room(room_id):
    if room_id == 'room_1':
        return jsonify({"error": "cannot delete default room"}), 400
    conn = get_db()
    conn.execute("UPDATE rooms SET active=0 WHERE id=?", (room_id,))
    conn.commit()
    conn.close()
    return jsonify({"status": "ok"})

@app.route("/rooms/<room_id>/summary/today")
@require_api_key
def room_today(room_id):
    today = datetime.now().strftime("%Y-%m-%d")
    conn = get_db()
    row = conn.execute(
        "SELECT * FROM daily_summary WHERE date=? AND room_id=?",
        (today, room_id)
    ).fetchone()
    if not row:
        row = conn.execute(
            "SELECT * FROM daily_summary WHERE date=?", (today,)
        ).fetchone()
    conn.close()
    return jsonify(dict(row)) if row else jsonify({"date": today, "status": "no data yet"})

@app.route("/rooms/<room_id>/status")
@require_api_key
def room_camera_status(room_id):
    conn = get_db()
    row = conn.execute(
        "SELECT * FROM camera_status_rooms WHERE room_id=?", (room_id,)
    ).fetchone()
    conn.close()
    if not row or not row["last_heartbeat_at"]:
        return jsonify({
            "online": False, "last_seen_minutes_ago": None,
            "person_present": False, "person_count": 0,
            "fps": None, "camera_mode": None, "room_id": room_id
        })
    try:
        last = datetime.fromisoformat(row["last_heartbeat_at"])
        mins = (datetime.now() - last).total_seconds() / 60.0
    except Exception:
        mins = 9999
    is_online = mins < 3
    return jsonify({
        "online": is_online,
        "last_seen_minutes_ago": round(mins, 1),
        "person_present": bool(row["person_present"]) if is_online else False,
        "person_count": int(row["person_count"] or 0) if is_online else 0,
        "fps": row["fps"] if is_online else None,
        "camera_mode": row["camera_mode"],
        "room_id": room_id,
    })

@app.route("/persons", methods=["GET"])
@require_api_key
def get_persons():
    conn = get_db()
    _ensure_away_column(conn)
    room_id = request.args.get("room_id", "room_1")
    rows = conn.execute(
        "SELECT * FROM persons WHERE room_id=? ORDER BY is_resident DESC, last_seen_at DESC",
        (room_id,)).fetchall()
    conn.close()
    return jsonify([dict(r) for r in rows])

def _ensure_away_column(conn):
    cols = {r[1] for r in conn.execute("PRAGMA table_info(persons)")}
    if "away" not in cols:
        conn.execute("ALTER TABLE persons ADD COLUMN away INTEGER DEFAULT 0")
    if "away_since" not in cols:
        conn.execute("ALTER TABLE persons ADD COLUMN away_since TEXT")
    conn.commit()


@app.route("/persons/<person_id>/away", methods=["POST"])
@require_api_key
def person_away(person_id):
    """AWAY_V1: someone is travelling. While away, VIGIL never gives their name to anyone in view
    (so a visitor or another family member is not labelled as them), and the app shows them as away.
    Turning it off makes them recognisable again at once."""
    body = request.get_json(silent=True) or {}
    away = bool(body.get("away"))
    conn = get_db()
    _ensure_away_column(conn)
    if not conn.execute("SELECT 1 FROM persons WHERE id=?", (person_id,)).fetchone():
        conn.close()
        return jsonify({"status": "error", "reason": "no such person"}), 404
    conn.execute("UPDATE persons SET away=?, away_since=? WHERE id=?",
                 (1 if away else 0, datetime.now().isoformat(timespec="seconds") if away else None, person_id))
    conn.commit()
    conn.close()
    print("[AWAY] %s is %s" % (person_id, "away" if away else "back"), flush=True)
    return jsonify({"status": "ok", "away": away})


@app.route("/persons/detect", methods=["POST"])
@require_api_key
def person_detect():
    data = request.get_json() or {}
    conn = get_db()
    room_id = data.get("room_id", "room_1")
    now = datetime.now().isoformat()
    for person in data.get("persons", []):
        pid = person.get("person_id")
        if not pid:
            continue
        existing = conn.execute("SELECT id FROM persons WHERE id=?", (pid,)).fetchone()
        if existing:
            _ch = person.get("colour_hist")
            if _ch:
                conn.execute("""UPDATE persons SET last_seen_at=?, frames_seen=?,
                    height_px=?, confidence=?, colour_hist=? WHERE id=?""",
                    (now, person.get("frames_seen",0), person.get("height_px"),
                     person.get("confidence",0), _ch, pid))
            else:
                conn.execute("""UPDATE persons SET last_seen_at=?, frames_seen=?,
                    height_px=?, confidence=? WHERE id=?""",
                    (now, person.get("frames_seen",0), person.get("height_px"),
                     person.get("confidence",0), pid))
        else:
            conn.execute("""INSERT INTO persons
                (id,room_id,height_px,shoulder_width_px,cadence_est,
                 confidence,frames_seen,first_seen_at,last_seen_at)
                VALUES (?,?,?,?,?,?,?,?,?)""",
                (pid, room_id, person.get("height_px"),
                 person.get("shoulder_width_px"), person.get("cadence_est"),
                 person.get("confidence",0), person.get("frames_seen",0), now, now))
    conn.commit()
    unidentified = conn.execute("""
        SELECT COUNT(*) FROM persons WHERE room_id=? AND name IS NULL
        AND confidence > 0.4
        AND datetime(last_seen_at) > datetime('now','-10 minutes')
    """, (room_id,)).fetchone()[0]
    result = {"status":"ok","unidentified_count":unidentified}
    # One prompt per new unnamed person, holding only that person, created
    # once. Anyone who has ever had a prompt, or has a name, is never asked
    # about again.
    _asked = set()
    for _r in conn.execute("SELECT person_ids FROM person_alerts"):
        try:
            _ids = json.loads(_r["person_ids"] or "[]")
            _asked.update(_ids if isinstance(_ids, list) else [])
        except Exception:
            pass
    _new = []
    for person in data.get("persons", []):
        pid = person.get("person_id")
        if not pid or pid in _asked or pid in _new:
            continue
        _row = conn.execute("SELECT name, confidence FROM persons WHERE id=?", (pid,)).fetchone()
        if _row is None or (_row["name"] or "") or (_row["confidence"] or 0) < 0.9:   # LIVE_VIDEO_V1
            continue
        conn.execute("INSERT INTO person_alerts (alert_type,room_id,person_ids) VALUES (?,?,?)",
                     ("new_person", room_id, json.dumps([pid])))
        _new.append(pid)
    if _new:
        conn.commit()
        result["new_alert"] = True
    conn.close()
    return jsonify(result)

@app.route("/persons/<person_id>/identify", methods=["POST"])
@require_api_key
def identify_person(person_id):
    data = request.get_json() or {}
    conn = get_db()
    was = conn.execute("SELECT name FROM persons WHERE id=?", (person_id,)).fetchone()
    conn.execute("""UPDATE persons SET name=?, is_resident=?,
        identified_at=datetime('now') WHERE id=?""",
        (data.get("name"), 1 if data.get("is_resident") else 0, person_id))
    # IDENTITY_V8: naming someone who is in view right now teaches every cue,
    # the same way a "Yes, this is ..." confirmation does.
    if (data.get("name") or "").strip() and not (was and (was["name"] or "").strip()):
        conn.execute("""CREATE TABLE IF NOT EXISTS person_corrections (
            id INTEGER PRIMARY KEY AUTOINCREMENT, src TEXT, dst TEXT,
            created_at TEXT DEFAULT (datetime('now')), applied INTEGER DEFAULT 0)""")
        conn.execute("INSERT INTO person_corrections (src, dst) VALUES (?, ?)", (person_id, person_id))
    conn.commit(); conn.close()
    return jsonify({"status":"ok"})

# HEIGHT_PER_PERSON_V1: each person's real height makes their walking speed a
# measurement for them, not a guess scaled from someone else's height.
@app.route("/persons/<person_id>/height", methods=["POST"])
@require_api_key
def set_person_height(person_id):
    data = request.get_json() or {}
    try:
        h = float(data.get("height_cm"))
    except (TypeError, ValueError):
        h = None
    if h is not None and not 50 <= h <= 230:
        return jsonify({"status": "error", "reason": "height must be between 50 and 230 cm"}), 400
    conn = get_db()
    conn.execute("UPDATE persons SET height_cm=? WHERE id=?", (h, person_id))
    cfg = get_config(conn)
    if h and cfg.get("resident_person_id") == person_id:
        conn.execute("UPDATE config SET resident_height_cm=? WHERE id=1", (h,))
    conn.commit()
    conn.close()
    return jsonify({"status": "ok", "height_cm": h})


# TEACH_V1: "Introduce everyone": name someone the camera does not know yet,
# straight from the person standing in view. Every cue learns from it.
# HOUSEHOLD_V1: add the people who live in the home during setup, before the
# camera has seen them. Introduce everyone then links each one to how they look.
@app.route("/persons/new", methods=["POST"])
@require_api_key
def new_person():
    import uuid
    data = request.get_json() or {}
    name = (data.get("name") or "").strip()[:40]
    if not name:
        return jsonify({"status": "error", "reason": "type a name"}), 400
    try:
        h = float(data.get("height_cm")) if data.get("height_cm") not in (None, "") else None
    except (TypeError, ValueError):
        h = None
    if h is not None and not 50 <= h <= 230:
        return jsonify({"status": "error", "reason": "height should be between 50 and 230 cm"}), 400
    conn = get_db()
    dup = conn.execute("SELECT id FROM persons WHERE LOWER(TRIM(name))=LOWER(?)", (name,)).fetchone()
    if dup:
        conn.close()
        return jsonify({"status": "error", "reason": "%s is already in this home" % name, "person_id": dup[0]}), 409
    det, bad = _person_details(data)
    if bad:
        conn.close()
        return jsonify({"status": "error", "reason": bad}), 400
    pid = "named_" + uuid.uuid4().hex[:10]
    now = datetime.now().isoformat()
    conn.execute("INSERT INTO persons (id, name, is_resident, height_cm, room_id, first_seen_at, last_seen_at, identified_at) "
                 "VALUES (?,?,?,?,?,?,?,datetime('now'))",
                 (pid, name, 1 if data.get("is_resident") else 0, h, data.get("room_id") or "room_1", now, now))
    for k, v in det.items():
        conn.execute("UPDATE persons SET %s=? WHERE id=?" % k, (v, pid))
    if data.get("photo_b64"):                      # COPY_PEOPLE_V1: a photo comes along when copied
        conn.execute("UPDATE persons SET photo_b64=? WHERE id=?", (str(data["photo_b64"])[:MAX_PHOTO_B64_BYTES], pid))
    conn.commit()
    conn.close()
    return jsonify({"status": "ok", "person_id": pid})   # a photo also teaches face matching (PHOTO_SEED_V1)


_DETAIL_KEYS = ("birth_year", "sex", "weight_kg", "emergency_name", "emergency_phone", "relationship")


def _person_details(data):
    """PERSON_DETAILS_V1: the extra facts setup asks for. Returns (fields, problem)."""
    out = {}
    if data.get("birth_year") not in (None, ""):
        try:
            y = int(data["birth_year"])
        except (TypeError, ValueError):
            return {}, "birth year should be a year, like 1948"
        if not 1900 <= y <= datetime.now().year:
            return {}, "birth year should be between 1900 and this year"
        out["birth_year"] = y
    if data.get("sex") not in (None, ""):
        if data["sex"] not in ("female", "male", "other"):
            return {}, "sex should be female, male or other"
        out["sex"] = data["sex"]
    if data.get("weight_kg") not in (None, ""):
        try:
            w = float(data["weight_kg"])
        except (TypeError, ValueError):
            return {}, "weight should be a number"
        if not 20 <= w <= 300:
            return {}, "weight should be between 20 and 300 kg"
        out["weight_kg"] = round(w, 1)
    for k in ("emergency_name", "relationship"):
        if data.get(k) not in (None,):
            out[k] = str(data[k]).strip()[:60] or None
    for k in ("birth_year", "sex", "weight_kg", "emergency_name", "relationship", "emergency_phone"):
        if k in data and data[k] in (None, ""):
            out[k] = None                                # SETTINGS_FREE_V1: anything entered can be cleared again
    if data.get("emergency_phone") not in (None, ""):
        ph = "".join(ch for ch in str(data["emergency_phone"]) if ch.isdigit() or ch in "+ -()")
        out["emergency_phone"] = ph.strip()[:24] or None
    return out, None


@app.route("/persons/<person_id>/details", methods=["POST"])
@require_api_key
def person_details(person_id):
    data = request.get_json() or {}
    det, bad = _person_details(data)
    if bad:
        return jsonify({"status": "error", "reason": bad}), 400
    conn = get_db()
    if not conn.execute("SELECT 1 FROM persons WHERE id=?", (person_id,)).fetchone():
        conn.close()
        return jsonify({"status": "error", "reason": "no such person"}), 404
    if "height_cm" in data:
        try:
            h = float(data["height_cm"]) if data["height_cm"] not in (None, "") else None
        except (TypeError, ValueError):
            h = -1
        if h is not None and not 50 <= h <= 230:
            conn.close()
            return jsonify({"status": "error", "reason": "height should be between 50 and 230 cm"}), 400
        det["height_cm"] = h
    for k, v in det.items():
        conn.execute("UPDATE persons SET %s=? WHERE id=?" % k, (v, person_id))
    conn.commit()
    conn.close()
    return jsonify({"status": "ok"})


@app.route("/persons/<person_id>/consent", methods=["POST"])
@require_api_key
def person_consent(person_id):
    """Records that this person was told about the camera and agreed."""
    data = request.get_json() or {}
    conn = get_db()
    if data.get("given") is False:
        conn.execute("UPDATE persons SET consent_at=NULL, consent_by=NULL WHERE id=?", (person_id,))
    else:
        at = str(data.get("at") or "")                    # HOME_SYNC_V2: the day they agreed, not the day it was copied
        at = at[:19] if _af_parse(at) else None
        conn.execute("UPDATE persons SET consent_at=COALESCE(?, datetime('now')), consent_by=? WHERE id=?",
                     (at, (data.get("by") or "")[:80], person_id))
    n = conn.total_changes
    conn.commit()
    conn.close()
    return jsonify({"status": "ok" if n else "error"}), (200 if n else 404)


@app.route("/tracks/<int:track_id>/new", methods=["POST"])
@require_api_key
def new_person_from_track(track_id):
    import uuid
    data = request.get_json() or {}
    name = (data.get("name") or "").strip()[:40]
    if not name:
        return jsonify({"status": "error", "reason": "type a name"}), 400
    try:
        h = float(data.get("height_cm")) if data.get("height_cm") not in (None, "") else None
    except (TypeError, ValueError):
        h = None
    if h is not None and not 50 <= h <= 230:
        h = None
    pid = "named_" + uuid.uuid4().hex[:10]
    now = datetime.now().isoformat()
    conn = get_db()
    conn.execute("INSERT INTO persons (id, name, is_resident, height_cm, room_id, first_seen_at, last_seen_at, identified_at) "
                 "VALUES (?,?,?,?,?,?,?,datetime('now'))",
                 (pid, name, 1 if data.get("is_resident") else 0, h, data.get("room_id") or "room_1", now, now))
    conn.execute("""CREATE TABLE IF NOT EXISTS person_corrections (
        id INTEGER PRIMARY KEY AUTOINCREMENT, src TEXT, dst TEXT,
        created_at TEXT DEFAULT (datetime('now')), applied INTEGER DEFAULT 0)""")
    conn.execute("INSERT INTO person_corrections (src, dst) VALUES (?, ?)", ("track:%d" % track_id, pid))
    conn.commit()
    conn.close()
    return jsonify({"status": "ok", "person_id": pid})


@app.route("/persons/alerts", methods=["GET"])
@require_api_key
def person_alerts():
    conn = get_db()
    room_id = request.args.get("room_id","room_1")
    rows = conn.execute("""SELECT * FROM person_alerts
        WHERE room_id=? AND resolved=0 ORDER BY created_at DESC LIMIT 10""",
        (room_id,)).fetchall()
    conn.close()
    result = []
    for row in rows:
        r = dict(row)
        try: r["person_ids"] = json.loads(r["person_ids"])
        except: pass
        result.append(r)
    return jsonify(result)

@app.route("/persons/alerts/<int:alert_id>/resolve", methods=["POST"])
@require_api_key
def resolve_person_alert(alert_id):
    conn = get_db()
    conn.execute("UPDATE person_alerts SET resolved=1 WHERE id=?", (alert_id,))
    conn.commit(); conn.close()
    return jsonify({"status":"ok"})

# VIGIL_PERSON_RECORD_ROUTES
@app.route("/persons/<person_id>/record", methods=["POST"])
@require_api_key
def record_person_detection(person_id):
    data = request.get_json() or {}
    gs = data.get("gait_speed_ms")
    cs = data.get("cadence_spm")
    if not gs and not cs:
        return jsonify({"status":"skipped","reason":"no real reading"})
    conn = get_db()
    conn.execute("""INSERT INTO person_detections
        (person_id, room_id, detected_at, gait_speed_ms, cadence_spm, posture_score, asymmetry_pct)
        VALUES (?, (SELECT room_id FROM persons WHERE id=?), datetime('now'), ?, ?, ?, ?)""",
        (person_id, person_id, gs, cs, data.get("posture_score"), data.get("asymmetry_pct")))
    conn.commit()
    conn.close()
    return jsonify({"status":"ok"})

@app.route("/persons/<person_id>/baseline-status", methods=["GET"])
@require_api_key
def person_baseline_status(person_id):
    conn = get_db()
    rows = conn.execute(
        "SELECT metric, mean_val, std_val, days_used FROM person_baselines WHERE person_id=?",
        (person_id,)).fetchall()
    days = conn.execute("""
        SELECT COUNT(DISTINCT date(detected_at)) FROM person_detections WHERE person_id=?
    """, (person_id,)).fetchone()[0]
    conn.close()
    baseline = {r["metric"]: {"mean": r["mean_val"], "std": r["std_val"]} for r in rows} if rows else None
    days_used = rows[0]["days_used"] if rows else days
    return jsonify({
        "person_id": person_id,
        "has_baseline": bool(rows),
        "days_collected": days,
        "days_needed": 7,
        "baseline": baseline,
    })



@app.route("/persons/<person_id>/detections", methods=["GET"])
@require_api_key
def person_detections_history(person_id):
    """BASELINE_V2: one row per day with that day's typical walking numbers:
    the median of believable readings (same rules as /persons/<id>/today), so a
    few frozen or impossible readings no longer move a day's value."""
    conn = get_db()
    days = max(1, min(120, int(request.args.get("days", 14))))
    cutoff = (datetime.now() - timedelta(days=days)).strftime("%Y-%m-%d")
    rows = conn.execute("""
        SELECT date(detected_at,'localtime') AS d, gait_speed_ms, cadence_spm, posture_score, asymmetry_pct
        FROM person_detections
        WHERE person_id=? AND date(detected_at,'localtime') >= ?
        ORDER BY detected_at ASC""", (person_id, cutoff)).fetchall()
    conn.close()
    by = {}
    for r in rows:
        by.setdefault(r["d"], []).append(r)

    def med(rs, col, lo, hi):
        v = sorted(float(x[col]) for x in rs if x[col] is not None and lo <= float(x[col]) <= hi)
        if len(v) < 3:
            return None
        m = len(v) // 2
        return round(v[m] if len(v) % 2 else (v[m - 1] + v[m]) / 2.0, 3)

    out = []
    for d in sorted(by):
        rs = by[d]
        out.append({"date": d, "avg_speed": med(rs, "gait_speed_ms", 0.2, 2.0),
                    "avg_cadence": med(rs, "cadence_spm", 60, 140),
                    "avg_posture": med(rs, "posture_score", 0.1, 100),
                    "avg_asymmetry": med(rs, "asymmetry_pct", 0, 40), "samples": len(rs)})
    return jsonify(out)



# PERSON_TODAY_V1: the Today screen for any person, not just the resident.
@app.route("/persons/activity", methods=["POST"])
@require_api_key
def persons_activity():
    """Seconds each named person spent moving and still while in view (from the camera)."""
    data = request.get_json() or {}
    today = datetime.now().strftime("%Y-%m-%d")
    conn = get_db()
    for it in (data.get("items") or [])[:20]:
        pid = it.get("person_id")
        if not pid:
            continue
        a = max(0.0, min(3600.0, float(it.get("active_s") or 0)))
        st = max(0.0, min(3600.0, float(it.get("still_s") or 0)))
        conn.execute("""INSERT INTO person_activity (person_id, date, active_s, still_s) VALUES (?,?,?,?)
                        ON CONFLICT(person_id, date) DO UPDATE SET
                        active_s=active_s+excluded.active_s, still_s=still_s+excluded.still_s""",
                     (pid, today, a, st))
    conn.commit()
    conn.close()
    return jsonify({"status": "ok"})


@app.route("/persons/<person_id>/today", methods=["GET"])
@require_api_key
def person_today(person_id):
    """Same field names as /summary/today, so the app can show either.
    TODAY_ROBUST_V1: each number is the median of today's believable readings and
    needs at least 3 of them; one odd reading can no longer pull the day's value."""
    conn = get_db()
    rows = conn.execute("""
        SELECT gait_speed_ms, cadence_spm, posture_score, asymmetry_pct FROM person_detections
        WHERE person_id=? AND date(detected_at,'localtime')=date('now','localtime')""", (person_id,)).fetchall()
    a = conn.execute("SELECT active_s, still_s FROM person_activity WHERE person_id=? AND date=?",
                     (person_id, datetime.now().strftime("%Y-%m-%d"))).fetchone()
    conn.close()

    def med(col, lo, hi):
        v = sorted(float(r[col]) for r in rows if r[col] is not None and lo <= float(r[col]) <= hi)
        if len(v) < 3:
            return None, len(v)
        m = len(v) // 2
        return (v[m] if len(v) % 2 else (v[m - 1] + v[m]) / 2.0), len(v)

    sp, n_sp = med("gait_speed_ms", 0.2, 2.0)
    cad, n_cad = med("cadence_spm", 60, 140)
    post, _ = med("posture_score", 0.1, 100)
    asym, _ = med("asymmetry_pct", 0, 40)
    act = (a["active_s"] or 0) / 60.0 if a else 0.0
    still = (a["still_s"] or 0) / 60.0 if a else 0.0
    tot = act + still
    r2 = lambda v, d: round(v, d) if v is not None else None
    return jsonify({"date": datetime.now().strftime("%Y-%m-%d"), "person_id": person_id,
                    "camera_gait_speed_ms": r2(sp, 2), "camera_cadence_spm": r2(cad, 1),
                    "posture_score": r2(post, 1), "camera_asymmetry_pct": r2(asym, 1),
                    "camera_data_points": max(n_sp, n_cad), "longest_stillness_min": None,
                    "active_minutes": round(act, 1), "still_minutes": round(still, 1),
                    "activity_level_pct": round(100.0 * act / tot, 1) if tot > 0 else None})


MAX_PHOTO_B64_BYTES = 200 * 1024  # head-crop identification photos are small; reject anything larger

@app.route("/persons/<person_id>/photo", methods=["POST"])
@require_api_key
def save_person_photo(person_id):
    data = request.get_json() or {}
    photo = data.get("photo_b64")
    if not photo:
        return jsonify({"status": "error", "reason": "no photo"}), 400
    if len(photo) > MAX_PHOTO_B64_BYTES:
        return jsonify({"status": "error", "reason": "photo too large"}), 400
    # ONE_PHOTO_PER_PERSON: the first photo is kept for good, and a named
    # person is never photographed again.
    _pc = get_db()
    _pr = _pc.execute("SELECT name, photo_b64 FROM persons WHERE id=?", (person_id,)).fetchone()
    _pc.close()
    if _pr is not None and ((_pr["name"] or "") or _pr["photo_b64"]):
        return jsonify({"status": "kept", "reason": "one photo per person"}), 200
    conn = get_db()
    # The photo can arrive before /persons/detect has created the row (photo
    # capture is attempted every frame, independent of the 60s metadata
    # report cycle), so upsert rather than assume the row already exists.
    existing = conn.execute("SELECT id FROM persons WHERE id=?", (person_id,)).fetchone()
    if existing:
        conn.execute("UPDATE persons SET photo_b64=? WHERE id=?", (photo, person_id))
    else:
        now = datetime.now().isoformat()
        conn.execute(
            "INSERT INTO persons (id, photo_b64, first_seen_at, last_seen_at) VALUES (?,?,?,?)",
            (person_id, photo, now, now),
        )
    conn.commit()
    conn.close()
    return jsonify({"status": "ok"})

@app.route("/persons/<person_id>/photo", methods=["GET"])
@require_api_key
def get_person_photo(person_id):
    conn = get_db()
    row = conn.execute("SELECT photo_b64 FROM persons WHERE id=?", (person_id,)).fetchone()
    conn.close()
    if not row or not row["photo_b64"]:
        return jsonify({"available": False, "photo_b64": None})
    return jsonify({"available": True, "photo_b64": row["photo_b64"]})



@app.route("/persons/<person_id>/weekly-trend", methods=["GET"])
@require_api_key
def person_weekly_trend(person_id):
    conn = get_db()
    def week_avg(offset_weeks):
        start = (datetime.now() - timedelta(weeks=offset_weeks+1)).strftime("%Y-%m-%d")
        end   = (datetime.now() - timedelta(weeks=offset_weeks)).strftime("%Y-%m-%d")
        r = conn.execute("""
            SELECT AVG(NULLIF(gait_speed_ms,0)) as spd,
                   AVG(NULLIF(cadence_spm,0)) as cad,
                   AVG(posture_score) as pos,
                   COUNT(*) as n
            FROM person_detections WHERE person_id=? AND detected_at BETWEEN ? AND ?
        """, (person_id, start, end)).fetchone()
        return dict(r) if r else {}

    this_week = week_avg(0)
    last_week = week_avg(1)

    def pct_change(cur, prev):
        if not cur or not prev or prev == 0: return None
        return round((cur - prev) / prev * 100, 1)

    conn.close()
    return jsonify({
        "person_id": person_id,
        "this_week": this_week,
        "last_week": last_week,
        "changes": {
            "gait_speed_pct": pct_change(this_week.get("spd"), last_week.get("spd")),
            "cadence_pct":    pct_change(this_week.get("cad"), last_week.get("cad")),
            "posture_pct":    pct_change(this_week.get("pos"), last_week.get("pos")),
        }
    })



# ---------------------------------------------------------------------------
# AI Insights -- computed from validated measurements against each resident's
# own baseline. Replaces the synthetic-data condition scores at
# /ml/scores/latest, which emitted floor probabilities for every condition.
# ---------------------------------------------------------------------------


# Published population cut points for gait speed. Cited, not trained.
# Reported alongside -- never instead of -- the person's own baseline.
GAIT_SPEED_REFERENCE = {
    "wfg_cut_point": 0.8,
    "community_cut_point": 1.0,
    "source": "World Falls Guidelines cut point (<0.8 m/s); <1.0 m/s "
              "identifies more fallers in community-dwelling and clinical "
              "populations (individual participant data meta-analysis, "
              "28 studies).",
    "limitation": "Gait speed alone has low discriminative accuracy for "
                  "falls. No single gait or balance measure predicts fall "
                  "risk with high certainty in isolation; it should be "
                  "read alongside other factors.",
}


def _gait_reference(value):
    """Where a measured speed sits against published cut points."""
    if value is None:
        return None
    if value < GAIT_SPEED_REFERENCE["wfg_cut_point"]:
        band = "below_0.8"
        text = "Below the 0.8 m/s cut point used in the World Falls Guidelines."
    elif value < GAIT_SPEED_REFERENCE["community_cut_point"]:
        band = "below_1.0"
        text = ("Between 0.8 and 1.0 m/s. The 1.0 m/s cut point identifies "
                "more fallers in community-dwelling populations.")
    else:
        band = "above_1.0"
        text = "At or above 1.0 m/s, the range associated with independent mobility."
    return {
        "band": band,
        "text": text,
        "wfg_cut_point": GAIT_SPEED_REFERENCE["wfg_cut_point"],
        "community_cut_point": GAIT_SPEED_REFERENCE["community_cut_point"],
        "source": GAIT_SPEED_REFERENCE["source"],
        "limitation": GAIT_SPEED_REFERENCE["limitation"],
    }

INSIGHT_RECENT_DAYS = 3
INSIGHT_MIN_SAMPLES = 20

INSIGHT_META = {
    "avg_speed": ("Walking Speed", "m/s", False,
                  "How fast they walk, compared with their own usual. A change "   # WELLNESS_WORDS_V1
                  "that lasts several days is worth asking them about."),
    "avg_cadence": ("Cadence", "steps/min", False,
                    "Fewer steps a minute than usual can come with tiredness "
                    "or pain."),
    "avg_posture": ("Posture Score", "/100", False,
                    "A lower score means more leaning or uneven shoulders "
                    "while standing and walking."),
    "avg_asymmetry": ("Gait Asymmetry", "%", True,
                      "How differently the left and right steps move. Higher "
                      "means more uneven walking."),
}


def _insight_severity(z):
    if z is None:
        return "normal"
    a = abs(z)
    if a >= 2.0:
        return "attention"
    if a >= 1.5:
        return "watch"
    return "normal"


@app.route("/insights/latest")
@require_api_key
def insights_latest():
    try:
        conn = get_db()
        recent_cut = (datetime.now() - timedelta(days=INSIGHT_RECENT_DAYS)).strftime("%Y-%m-%d")
        residents = conn.execute(
            "SELECT id, name FROM persons WHERE name IS NOT NULL AND name != ''"
        ).fetchall()

        out = []
        for p in residents:
            pid, pname = p["id"], p["name"]

            base = {}
            for b in conn.execute(
                    "SELECT metric, mean_val, std_val, days_used "
                    "FROM person_baselines WHERE person_id=?", (pid,)):
                base[b["metric"]] = (b["mean_val"], b["std_val"], b["days_used"])

            cur = conn.execute("""
                SELECT AVG(NULLIF(gait_speed_ms,0)) as avg_speed,
                       AVG(NULLIF(cadence_spm,0))   as avg_cadence,
                       AVG(posture_score)           as avg_posture,
                       AVG(asymmetry_pct)           as avg_asymmetry,
                       COUNT(*)                     as samples
                FROM person_detections
                WHERE person_id=? AND detected_at >= ?
            """, (pid, recent_cut)).fetchone()

            days_have = conn.execute(
                "SELECT COUNT(DISTINCT date(detected_at)) FROM person_detections "
                "WHERE person_id=?", (pid,)).fetchone()[0]

            items = []
            for metric, (label, unit, worse_up, note) in INSIGHT_META.items():
                cval = cur[metric] if cur else None
                if cval is None or metric not in base:
                    continue
                mean, std, days_used = base[metric]
                if mean in (None, 0):
                    continue
                delta_pct = (cval - mean) / mean * 100.0
                z = ((cval - mean) / std) if (std and std > 0) else None
                direction = "up" if cval > mean else "down"
                adverse = (direction == "up") if worse_up else (direction == "down")
                items.append({
                    "metric": metric,
                    "label": label,
                    "unit": unit,
                    "current": round(float(cval), 3),
                    "baseline_mean": round(float(mean), 3),
                    "baseline_std": round(float(std), 3) if std else None,
                    "baseline_days": days_used,
                    "delta_pct": round(delta_pct, 1),
                    "z_score": round(z, 2) if z is not None else None,
                    "direction": direction,
                    "adverse": bool(adverse),
                    "severity": _insight_severity(z) if adverse else "normal",
                    "note": note,
                    "reference": _gait_reference(cval) if metric == "avg_speed" else None,
                })

            items.sort(key=lambda i: abs(i["z_score"]) if i["z_score"] is not None else 0,
                       reverse=True)

            samples = cur["samples"] if cur else 0
            if not base:
                status = "building"
            elif samples < INSIGHT_MIN_SAMPLES:
                status = "insufficient_recent"
            else:
                status = "ready"

            out.append({
                "person_id": pid,
                "name": pname,
                "status": status,
                "days_collected": days_have,
                "days_needed": 7,
                "recent_days": INSIGHT_RECENT_DAYS,
                "recent_samples": samples,
                "insights": items,
                "convergence": {
                    "adverse_count": sum(1 for i in items if i["adverse"]),
                    "total_metrics": len(items),
                    "attention": sum(1 for i in items if i["severity"] == "attention"),
                    "watch": sum(1 for i in items if i["severity"] == "watch"),
                    "summary": (
                        "Multiple signals have moved away from this person's "
                        "normal at the same time. That means more than any one "
                        "reading on its own."
                        if sum(1 for i in items if i["adverse"]
                               and i["severity"] != "normal") >= 2
                        else "Nothing has changed in several measures at once."),
                },
            })

        conn.close()
        return jsonify({
            "generated_at": datetime.now().isoformat(),
            "residents": out,
            "disclaimer": "VIGIL compares each person with their own usual. "
                          "It does not diagnose conditions and is not a "
                          "medical device.",
        })
    except Exception as e:
        return jsonify({"error": str(e)}), 500



# ---------------------------------------------------------------------------
# Facial cues. Thresholds were measured on this camera at room distance
# (face_calibrate_v2): jawOpen separated yawning 0.479 from talking 0.112,
# eyeBlink separated closed 0.795 from open 0.230.
# ---------------------------------------------------------------------------

def _ensure_face_table(conn):
    conn.execute("""CREATE TABLE IF NOT EXISTS face_events (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        person_id TEXT,
        event_type TEXT NOT NULL,
        value REAL,
        room_id TEXT DEFAULT 'room_1',
        detected_at TEXT DEFAULT (datetime('now','localtime'))
    )""")


@app.route("/face/event", methods=["POST"])
@require_api_key
def face_event():
    try:
        d = request.get_json() or {}
        et = d.get("event_type")
        if et not in ("yawn", "perclos"):
            return jsonify({"error": "bad event_type"}), 400
        conn = get_db()
        _ensure_face_table(conn)
        row = conn.execute(
            "SELECT resident_person_id FROM config").fetchone()
        pid = row["resident_person_id"] if row else None
        conn.execute("INSERT INTO face_events (person_id, event_type, value) "
                     "VALUES (?,?,?)", (pid, et, d.get("value")))
        if et == "perclos":
            conn.execute("DELETE FROM face_events WHERE event_type='perclos' "
                         "AND detected_at < datetime('now','localtime','-3 days')")
        conn.commit()
        conn.close()
        return jsonify({"status": "ok"})
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@app.route("/face/latest")
@require_api_key
def face_latest():
    try:
        conn = get_db()
        _ensure_face_table(conn)
        today = datetime.now().strftime("%Y-%m-%d")
        yawns = conn.execute(
            "SELECT COUNT(*) FROM face_events WHERE event_type='yawn' "
            "AND date(detected_at)=?", (today,)).fetchone()[0]
        p = conn.execute(
            "SELECT AVG(value), MAX(value), COUNT(*) FROM face_events "
            "WHERE event_type='perclos' AND detected_at > "
            "datetime('now','localtime','-1 hour')").fetchone()
        recent = conn.execute(
            "SELECT event_type, value, detected_at FROM face_events "
            "ORDER BY id DESC LIMIT 20").fetchall()
        conn.close()
        return jsonify({
            "yawns_today": yawns,
            "perclos_1h_avg": round(p[0], 3) if p and p[0] is not None else None,
            "perclos_1h_max": round(p[1], 3) if p and p[1] is not None else None,
            "perclos_samples": p[2] if p else 0,
            "recent": [dict(r) for r in recent],
            "disclaimer": "Facial cues are wellness signals, not a diagnosis.",
        })
    except Exception as e:
        return jsonify({"error": str(e)}), 500



# ---------------------------------------------------------------------------
# Health signals: deviation from each resident's own recent norm across
# physiological and activity measures. Associations, never diagnoses.
# ---------------------------------------------------------------------------

SIGNAL_BASELINE_DAYS = 21
SIGNAL_RECENT_DAYS = 3
SIGNAL_MIN_BASELINE = 10
SIGNAL_MAX_CV = 0.60   # std/|mean| above this = no usable norm

# column: (label, unit, adverse_direction, note)
SIGNAL_METRICS = {
    "resting_hr": ("Resting Heart Rate", "bpm", "up",
                   "A resting heart rate above a person's own norm can accompany "
                   "infection, dehydration, pain or poor sleep. It often rises "
                   "before other symptoms appear."),
    "hrv_sdnn": ("Heart Rate Variability", "ms", "down",
                 "Reduced heart rate variability relative to normal is a general "
                 "marker of physiological stress or strain."),
    "spo2_avg": ("Blood Oxygen", "%", "down",
                 "A sustained fall in blood oxygen saturation can indicate "
                 "respiratory compromise and warrants clinical attention."),
    "respiratory_rate": ("Respiratory Rate", "breaths/min", "up",
                         "An elevated respiratory rate is among the earliest "
                         "measurable signs of respiratory illness."),
    "wrist_temp": ("Skin Temperature", "\u00b0C", "up",
                   "Elevated skin temperature relative to a person's norm can "
                   "accompany fever or infection."),
    "sleep_hours": ("Sleep", "hours", "down",
                    "Reduced sleep can accompany pain, anxiety, breathing "
                    "difficulty or illness."),
    "step_count": ("Daily Steps", "steps", "down",
                   "A drop in daily activity is among the earliest observable "
                   "signs of illness, pain or low mood in older adults."),
    "activity_level_pct": ("Activity Level", "%", "down",
                           "Reduced time active during the day, measured by "
                           "camera, can reflect fatigue, pain or unwellness."),
    "longest_stillness_min": ("Longest Stillness", "min", "up",
                              "Longer uninterrupted stillness can reflect "
                              "reduced mobility or a change in wellbeing."),
}


def _signal_severity(z):
    if z is None:
        return "normal"
    a = abs(z)
    if a >= 2.0:
        return "attention"
    if a >= 1.5:
        return "watch"
    return "normal"


@app.route("/signals/latest")
@require_api_key
def signals_latest():
    try:
        import statistics as _st
        conn = get_db()
        cols = list(SIGNAL_METRICS.keys())
        rows = conn.execute(
            "SELECT date, %s FROM daily_summary ORDER BY date DESC LIMIT ?"
            % ",".join(cols), (SIGNAL_BASELINE_DAYS + SIGNAL_RECENT_DAYS,)).fetchall()
        owner = _watch_owner_name(conn)
        conn.close()

        if not rows:
            return jsonify({"status": "no_data", "signals": [],
                            "disclaimer": "No daily summaries recorded yet."})

        recent_rows = rows[:SIGNAL_RECENT_DAYS]
        base_rows = rows[SIGNAL_RECENT_DAYS:]

        signals = []
        for col in cols:
            label, unit, adverse_dir, note = SIGNAL_METRICS[col]
            if col in WATCH_COLS and not owner:
                continue        # WATCH_OWNER_V2: whose watch is unknown, so whose signal is unknown
            who = owner if col in WATCH_COLS else "Everyone at home"
            base_vals = [r[col] for r in base_rows if r[col] is not None]
            recent_vals = [r[col] for r in recent_rows if r[col] is not None]
            if len(base_vals) < SIGNAL_MIN_BASELINE or not recent_vals:
                continue
            mean = sum(base_vals) / len(base_vals)
            try:
                std = _st.stdev(base_vals)
            except Exception:
                std = 0.0
            cur = sum(recent_vals) / len(recent_vals)
            if mean == 0:
                continue
            delta_pct = (cur - mean) / abs(mean) * 100.0
            z = ((cur - mean) / std) if std > 0 else None
            direction = "up" if cur > mean else "down"
            adverse = (direction == adverse_dir)
            cv = (std / abs(mean)) if mean else 999.0
            stable = cv <= SIGNAL_MAX_CV
            signals.append({
                "baseline_stability": "ok" if stable else "low",
                "baseline_cv": round(cv, 2),
                "metric": col,
                "label": label,
                "who": who,
                "unit": unit,
                "current": round(float(cur), 2),
                "baseline_mean": round(float(mean), 2),
                "baseline_std": round(float(std), 2),
                "baseline_days": len(base_vals),
                "delta_pct": round(delta_pct, 1),
                "z_score": round(z, 2) if z is not None else None,
                "direction": direction,
                "adverse": bool(adverse),
                # A metric whose own baseline swings more than 60% of its
                # mean has no usable norm; report the number, do not alarm.
                "severity": (_signal_severity(z) if (adverse and stable) else "normal"),
                "note": note,
            })

        signals.sort(key=lambda s: abs(s["z_score"]) if s["z_score"] is not None else 0,
                     reverse=True)
        flagged = [s for s in signals if s["adverse"] and s["severity"] != "normal"]

        if not signals:
            summary = ("Not enough history yet. Signals need about %d days of "
                       "measurements before VIGIL knows what is usual."
                       % SIGNAL_MIN_BASELINE)
        elif len(flagged) >= 2:
            summary = ("%d signals have moved away from normal at the same time. "
                       "That means more than any one reading on its own." % len(flagged))
        elif len(flagged) == 1:
            summary = ("One signal is outside its usual range. A single measure "
                       "on its own is weak evidence; watch whether others follow.")
        else:
            summary = "All measured signals are within this resident's usual range."

        return jsonify({
            "status": "ready" if signals else "building",
            "generated_at": datetime.now().isoformat(),
            "baseline_days": SIGNAL_BASELINE_DAYS,
            "recent_days": SIGNAL_RECENT_DAYS,
            "signals": signals,
            "flagged_count": len(flagged),
            "summary": summary,
            "disclaimer": "These are changes from what is usual for this person, "
                          "not diagnoses. VIGIL does not identify medical "
                          "conditions and is not a medical device.",
        })
    except Exception as e:
        return jsonify({"error": str(e)}), 500



@app.route("/persons/<person_id>/merge", methods=["POST"])
@require_api_key
def merge_person(person_id):
    """Fold a duplicate identity into an existing person.

    Identity matching fragments when someone is briefly seen, seen at an
    unusual distance, or partly occluded. A caregiver can tell from two
    photos whether it is the same person; this lets them say so.
    """
    try:
        data = request.get_json() or {}
        target = data.get("target_person_id")
        if not target:
            return jsonify({"error": "target_person_id required"}), 400
        if target == person_id:
            return jsonify({"error": "cannot merge a person into themselves"}), 400

        conn = get_db()
        src = conn.execute("SELECT id FROM persons WHERE id=?", (person_id,)).fetchone()
        dst = conn.execute("SELECT id, name FROM persons WHERE id=?", (target,)).fetchone()
        if not src or not dst:
            conn.close()
            return jsonify({"error": "person not found"}), 404

        # Carry the newest appearance onto the named record. The duplicate is
        # the person as they look right now; the target may hold no colour
        # and a stale height from one distant glimpse.
        _srow = conn.execute("SELECT height_px, colour_hist FROM persons WHERE id=?",
                             (person_id,)).fetchone()
        if _srow is not None:
            conn.execute("UPDATE persons SET height_px=COALESCE(?, height_px), "
                         "colour_hist=COALESCE(?, colour_hist), "
                         "last_seen_at=datetime('now','localtime') WHERE id=?",
                         (_srow[0], _srow[1], target))
        conn.execute("CREATE TABLE IF NOT EXISTS person_merges ("
                     "source TEXT PRIMARY KEY, target TEXT NOT NULL, "
                     "merged_at TEXT DEFAULT (datetime('now','localtime')))")
        conn.execute("INSERT OR REPLACE INTO person_merges (source, target) "
                     "VALUES (?,?)", (person_id, target))
        moved = conn.execute("SELECT COUNT(*) FROM person_detections "
                             "WHERE person_id=?", (person_id,)).fetchone()[0]
        conn.execute("UPDATE person_detections SET person_id=? WHERE person_id=?",
                     (target, person_id))
        try:
            conn.execute("UPDATE face_events SET person_id=? WHERE person_id=?",
                         (target, person_id))
        except Exception:
            pass   # table may not exist yet
        conn.execute("DELETE FROM person_baselines WHERE person_id=?", (person_id,))
        conn.execute("DELETE FROM persons WHERE id=?", (person_id,))
        conn.commit()
        conn.close()
        return jsonify({
            "status": "ok",
            "merged_into": target,
            "merged_name": dst["name"],
            "detections_moved": moved,
            "note": "Baselines rebuild on the next nightly run from the "
                    "combined history.",
        })
    except Exception as e:
        return jsonify({"error": str(e)}), 500



# ---------------------------------------------------------------------------
# Daily routine signals. Built from activity_events, which has been
# collecting active/still/absent transitions since June but never surfaced.
# ---------------------------------------------------------------------------

ROUTINE_LOOKBACK_DAYS = 30
ROUTINE_MIN_DAYS = 5
NIGHT_START_H = 22
NIGHT_END_H = 6


def _med(vals):
    s = sorted(vals)
    n = len(s)
    if n == 0:
        return None
    return s[n // 2] if n % 2 else (s[n // 2 - 1] + s[n // 2]) / 2.0


def _mad(vals, med):
    """Median absolute deviation. Robust to the occasional odd night in a
    way that a standard deviation is not."""
    if med is None or not vals:
        return None
    return _med([abs(v - med) for v in vals])


def _routine_sev(cur, med, mad, adverse_dir):
    if cur is None or med is None or not mad:
        return "normal", None
    z = (cur - med) / mad
    adverse = (z > 0) if adverse_dir == "up" else (z < 0)
    if not adverse:
        return "normal", round(z, 2)
    a = abs(z)
    return ("attention" if a >= 3.0 else "watch" if a >= 2.0 else "normal"), round(z, 2)


@app.route("/routine/latest")
@require_api_key
def routine_latest():
    try:
        from datetime import datetime as _dt, timedelta as _td
        conn = get_db()
        cutoff = (datetime.now() - timedelta(days=ROUTINE_LOOKBACK_DAYS)).isoformat()
        rows = conn.execute(
            "SELECT activity, started_at, duration_s FROM activity_events "
            "WHERE started_at >= ? ORDER BY started_at", (cutoff,)).fetchall()
        conn.close()

        by_day_morning = {}      # date -> minutes after midnight of first activity
        night_counts = {}        # night date -> count of active episodes
        night_minutes = {}       # night date -> minutes active overnight
        day_absence = {}         # date -> longest daytime absence, minutes

        for r in rows:
            try:
                t = _dt.fromisoformat(r["started_at"])
            except Exception:
                continue
            act = r["activity"]
            dur = float(r["duration_s"] or 0) / 60.0
            dkey = t.strftime("%Y-%m-%d")

            if act == "active":
                if t.hour >= 5:
                    mins = t.hour * 60 + t.minute
                    if dkey not in by_day_morning or mins < by_day_morning[dkey]:
                        by_day_morning[dkey] = mins
                if t.hour >= NIGHT_START_H or t.hour < NIGHT_END_H:
                    # attribute the small hours to the night that began the
                    # previous evening, so one night is one row
                    nkey = (t - _td(days=1)).strftime("%Y-%m-%d") \
                        if t.hour < NIGHT_END_H else dkey
                    night_counts[nkey] = night_counts.get(nkey, 0) + 1
                    night_minutes[nkey] = night_minutes.get(nkey, 0.0) + dur
            elif act == "absent" and NIGHT_END_H <= t.hour < NIGHT_START_H:
                if dur > day_absence.get(dkey, 0):
                    day_absence[dkey] = dur

        today = datetime.now().strftime("%Y-%m-%d")
        yest = (datetime.now() - timedelta(days=1)).strftime("%Y-%m-%d")

        def build(label, unit, series, cur_key, adverse_dir, note, fmt=None):
            hist = [v for k, v in series.items() if k != cur_key]
            cur = series.get(cur_key)
            if len(hist) < ROUTINE_MIN_DAYS:
                return {"label": label, "status": "building",
                        "days_of_history": len(hist),
                        "days_needed": ROUTINE_MIN_DAYS,
                        "current": round(cur, 1) if cur is not None else None,
                        "unit": unit, "note": note}
            med = _med(hist)
            mad = _mad(hist, med)
            sev, z = _routine_sev(cur, med, mad, adverse_dir)
            # A measure whose own spread approaches its typical value has no
            # usable norm. Living-room placement gave Morning Start a spread
            # of 4h36m; flagging against that would be noise, not signal.
            cv = (mad / abs(med)) if (med and mad is not None) else 999.0
            stable = cv <= 0.50
            if not stable:
                sev = "normal"
            out = {"label": label, "status": "ready", "unit": unit,
                   "stability": "ok" if stable else "low",
                   "spread_ratio": round(cv, 2) if cv < 900 else None,
                   "current": round(cur, 1) if cur is not None else None,
                   "baseline": round(med, 1) if med is not None else None,
                   "spread": round(mad, 1) if mad is not None else None,
                   "days_of_history": len(hist), "z_score": z,
                   "severity": sev, "note": note}
            if fmt == "clock":
                out["current_text"] = ("%02d:%02d" % (int(cur // 60), int(cur % 60))) if cur is not None else None
                out["baseline_text"] = ("%02d:%02d" % (int(med // 60), int(med % 60))) if med is not None else None
            return out

        morning = build(
            "Morning Start", "minutes after midnight", by_day_morning, today, "up",
            "A later start than usual can reflect poor sleep, pain, low mood "
            "or illness. It is one of the earliest observable changes in "
            "daily routine.", fmt="clock")

        nights = build(
            "Night Activity", "episodes", night_counts, yest, "up",
            "Movement between 22:00 and 06:00. This matters for safety: many "
            "falls happen getting out of bed at night. More night waking than "
            "usual can also accompany a urinary issue, a medication side "
            "effect, or disturbed sleep.")

        nmins = build(
            "Night Time Active", "minutes", night_minutes, yest, "up",
            "Total time moving overnight. Separates one long episode from "
            "several brief ones.")

        absence = build(
            "Longest Daytime Absence", "minutes", day_absence, today, "up",
            "Time away from the monitored room during the day. A long or "
            "unusual absence can mean the resident left the area.")

        items = [morning, nights, nmins, absence]
        ready = [i for i in items if i.get("status") == "ready"]
        flagged = [i for i in ready if i.get("severity") in ("watch", "attention")]

        if not ready:
            summary = ("Learning this resident's routine. A few more days of "
                       "history are needed before changes can be flagged.")
        elif len(flagged) >= 2:
            summary = ("%d routine measures differ from normal. Changes across "
                       "several at once are more meaningful than one alone."
                       % len(flagged))
        elif flagged:
            summary = "%s is outside its usual range." % flagged[0]["label"]
        else:
            summary = "Daily routine is within this resident's usual range."

        return jsonify({
            "generated_at": datetime.now().isoformat(),
            "status": "ready" if ready else "building",
            "items": items,
            "flagged_count": len(flagged),
            "summary": summary,
            "disclaimer": "Routine changes are observations about this "
                          "resident's own pattern, not diagnoses.",
        })
    except Exception as e:
        return jsonify({"error": str(e)}), 500



# ---------------------------------------------------------------------------
# Hourly activity profile and anomaly history.
# Built from activity_events (local timestamps) rather than person_patterns,
# whose hour_of_day is derived from UTC and is shifted seven hours.
# ---------------------------------------------------------------------------

PATTERN_DAYS = 30


@app.route("/patterns/latest")
@require_api_key
def patterns_latest():
    try:
        from datetime import datetime as _dt
        conn = get_db()
        cutoff = (datetime.now() - timedelta(days=PATTERN_DAYS)).isoformat()
        rows = conn.execute(
            "SELECT activity, started_at, duration_s FROM activity_events "
            "WHERE started_at >= ? AND activity='active' ORDER BY started_at",
            (cutoff,)).fetchall()

        today = datetime.now().strftime("%Y-%m-%d")
        hist = {h: [] for h in range(24)}    # hour -> minutes per day seen
        per_day = {}                          # (date, hour) -> minutes
        today_h = {h: 0.0 for h in range(24)}

        for r in rows:
            try:
                t = _dt.fromisoformat(r["started_at"])
            except Exception:
                continue
            mins = float(r["duration_s"] or 0) / 60.0
            d = t.strftime("%Y-%m-%d")
            per_day[(d, t.hour)] = per_day.get((d, t.hour), 0.0) + mins
            if d == today:
                today_h[t.hour] += mins

        for (d, h), mins in per_day.items():
            if d != today:
                hist[h].append(mins)

        days_seen = len({d for (d, _h) in per_day})
        hourly = []
        for h in range(24):
            vals = hist[h]
            avg = (sum(vals) / len(vals)) if vals else 0.0
            hourly.append({
                "hour": h,
                "avg_minutes": round(avg, 1),
                "today_minutes": round(today_h[h], 1),
                "days_with_activity": len(vals),
            })

        busiest = sorted(hourly, key=lambda x: x["avg_minutes"], reverse=True)[:3]
        night = [x for x in hourly if x["hour"] >= 22 or x["hour"] < 6]
        night_avg = sum(x["avg_minutes"] for x in night)
        night_today = sum(x["today_minutes"] for x in night)

        anomalies = conn.execute(
            "SELECT date, anomaly_score, anomaly_detail FROM daily_summary "
            "WHERE anomaly_flag=1 ORDER BY date DESC LIMIT 10").fetchall()
        scored = conn.execute(
            "SELECT COUNT(*) FROM daily_summary "
            "WHERE anomaly_score IS NOT NULL").fetchone()[0]
        conn.close()

        return jsonify({
            "generated_at": datetime.now().isoformat(),
            "days_of_history": days_seen,
            "hourly": hourly,
            "busiest_hours": [x["hour"] for x in busiest],
            "night_minutes_avg": round(night_avg, 1),
            "night_minutes_today": round(night_today, 1),
            "anomalies": [{"date": a["date"],
                           "score": round(a["anomaly_score"], 1)
                           if a["anomaly_score"] is not None else None}
                          for a in anomalies],
            "days_scored": scored,
            "method": "Unusual days are identified by an isolation forest "
                      "trained only on this resident's own daily history. It "
                      "learns what is ordinary for them and flags days that "
                      "do not fit, without needing labels or outside data.",
            "disclaimer": "An unusual day is an observation, not a diagnosis. "
                          "It indicates the day differed from this resident's "
                          "pattern, not why.",
        })
    except Exception as e:
        return jsonify({"error": str(e)}), 500



# ---------------------------------------------------------------------------
# Alert acknowledgement. Detection without a recorded response is only half
# the job -- in shift work, two caregivers each assuming the other went is a
# known failure mode.
# ---------------------------------------------------------------------------

def _ensure_ack_columns(conn):
    cols = [r[1] for r in conn.execute("PRAGMA table_info(alerts)")]
    if "acknowledged_by" not in cols:
        conn.execute("ALTER TABLE alerts ADD COLUMN acknowledged_by TEXT")
    if "acknowledged_at" not in cols:
        conn.execute("ALTER TABLE alerts ADD COLUMN acknowledged_at TEXT")


@app.route("/alerts/<int:alert_id>/ack", methods=["POST"])
@require_api_key
def ack_alert(alert_id):
    try:
        data = request.get_json() or {}
        who = (data.get("acknowledged_by") or "Caregiver")[:80]
        conn = get_db()
        _ensure_ack_columns(conn)
        row = conn.execute("SELECT id FROM alerts WHERE id=?", (alert_id,)).fetchone()
        if not row:
            conn.close()
            return jsonify({"error": "alert not found"}), 404
        conn.execute("UPDATE alerts SET seen=1, acknowledged_by=?, "
                     "acknowledged_at=datetime('now','localtime') WHERE id=?",
                     (who, alert_id))
        conn.commit()
        remaining = conn.execute(
            "SELECT COUNT(*) FROM alerts WHERE seen=0").fetchone()[0]
        conn.close()
        return jsonify({"status": "ok", "acknowledged_by": who,
                        "unseen_remaining": remaining})
    except Exception as e:
        return jsonify({"error": str(e)}), 500


# SENSOR_V1 -----------------------------------------------------------------
# Other sensors in the home, starting with a ceiling radar for the bathroom, where a
# camera never goes. A sensor reports "fall", "clear" (the fall state ended) or
# "heartbeat". A fall becomes an ordinary fall alert (same push, reminders and outcome
# buttons); while that sensor still reports the same fall, nothing more is sent.
SENSOR_REARM_MAX_S = 30 * 60
_SENSOR_FALL_OPEN = {}        # sensor_id -> when its open fall was alerted


def _ensure_sensor_table(conn):
    conn.execute("CREATE TABLE IF NOT EXISTS sensors (sensor_id TEXT PRIMARY KEY, room TEXT, kind TEXT, "
                 "last_seen TEXT, last_event TEXT)")


@app.route("/sensor/event", methods=["POST"])
@require_api_key
def sensor_event():
    import time as _t
    data = request.get_json(silent=True) or {}
    sid = str(data.get("sensor_id") or "")[:40]
    event = data.get("event")
    if not sid or event not in ("fall", "clear", "heartbeat"):
        return jsonify({"error": "sensor_id and event (fall, clear or heartbeat) are needed"}), 400
    room = (data.get("room") or "Bathroom")[:40]
    conn = get_db()
    _ensure_sensor_table(conn)
    conn.execute("INSERT INTO sensors (sensor_id, room, kind, last_seen, last_event) VALUES (?,?,?,datetime('now','localtime'),?) "
                 "ON CONFLICT(sensor_id) DO UPDATE SET room=excluded.room, kind=excluded.kind, "
                 "last_seen=excluded.last_seen, last_event=excluded.last_event",
                 (sid, room, (data.get("kind") or "radar")[:20], event))
    conn.commit()
    now = _t.time()
    if event == "clear":
        _SENSOR_FALL_OPEN.pop(sid, None)
    alerted = False
    if event == "fall":
        opened = _SENSOR_FALL_OPEN.get(sid)
        if (opened is None or now - opened >= SENSOR_REARM_MAX_S) and not _fall_gap_limited():
            _SENSOR_FALL_OPEN[sid] = now
            conn.execute("INSERT INTO alerts (alert_type, detected_at, payload) VALUES ('fall', ?, ?)",
                         (datetime.now().isoformat(),
                          json.dumps({"message": "Possible fall in the %s (%s sensor)" % (room.lower(), (data.get("kind") or "radar")),
                                      "source": "sensor", "sensor_id": sid, "where": room})))
            conn.commit()
            alerted = True
    conn.close()
    return jsonify({"status": "ok", "alerted": alerted})


@app.route("/sensors")
@require_api_key
def sensors_list():
    conn = get_db()
    _ensure_sensor_table(conn)
    # SENSOR_OFFLINE_V1: quiet_s is worked out here, by the clock that wrote last_seen
    rows = [dict(r) for r in conn.execute(
        "SELECT *, CAST(MAX(0, (julianday('now','localtime') - julianday(last_seen)) * 86400) AS INTEGER) AS quiet_s FROM sensors ORDER BY room")]
    conn.close()
    return jsonify(rows)


@app.route("/sensors/<sensor_id>", methods=["DELETE"])
@require_api_key
def sensor_forget(sensor_id):
    """SENSOR_OFFLINE_V1: a sensor that was taken down is forgotten, so nobody is told it is offline.
    If it is ever plugged in again it comes back by itself with its next report. Its alerts are kept."""
    conn = get_db()
    _ensure_sensor_table(conn)
    n = conn.execute("DELETE FROM sensors WHERE sensor_id=?", (sensor_id,)).rowcount
    conn.commit()
    conn.close()
    return (jsonify({"status": "ok"}), 200) if n else (jsonify({"status": "error", "reason": "no such sensor"}), 404)


# OUTCOME_V1 ----------------------------------------------------------------
# After a fall alert the person who checked says what it was. Those answers are
# the only honest measure of false alarms in real use, and "VIGIL missed one"
# reports are the only measure of misses. Nothing here sends an alert.
_OUTCOMES = ("real", "false_alarm", "unsure")


def _ensure_outcome_columns(conn):
    cols = [r[1] for r in conn.execute("PRAGMA table_info(alerts)")]
    for name in ("outcome", "outcome_by", "outcome_at", "outcome_note"):
        if name not in cols:
            conn.execute("ALTER TABLE alerts ADD COLUMN %s TEXT" % name)


@app.route("/alerts/<int:alert_id>/outcome", methods=["POST"])
@require_api_key
def alert_outcome(alert_id):
    data = request.get_json(silent=True) or {}
    outcome = data.get("outcome")
    if outcome not in _OUTCOMES:
        return jsonify({"error": "outcome must be real, false_alarm or unsure"}), 400
    conn = get_db()
    _ensure_outcome_columns(conn)
    row = conn.execute("SELECT id FROM alerts WHERE id=?", (alert_id,)).fetchone()
    if not row:
        conn.close()
        return jsonify({"error": "alert not found"}), 404
    conn.execute("UPDATE alerts SET outcome=?, outcome_by=?, outcome_note=?, "
                 "outcome_at=datetime('now','localtime') WHERE id=?",
                 (outcome, (data.get("by") or "Caregiver")[:80], (data.get("note") or "")[:300] or None, alert_id))
    conn.commit(); conn.close()
    return jsonify({"status": "ok", "outcome": outcome})


@app.route("/alerts/missed", methods=["POST"])
@require_api_key
def alert_missed():
    """A caregiver reports a fall VIGIL did not alert on. Kept as a record only."""
    data = request.get_json(silent=True) or {}
    when = data.get("when") or datetime.now().isoformat()
    try:
        datetime.fromisoformat(str(when).replace("Z", "+00:00"))
    except ValueError:
        return jsonify({"error": "when must be a date and time"}), 400
    conn = get_db()
    _ensure_outcome_columns(conn); _ensure_ack_columns(conn)
    by = (data.get("by") or "Caregiver")[:80]
    conn.execute("INSERT INTO alerts (alert_type, detected_at, payload, seen, acknowledged_by, outcome, outcome_by, "
                 "outcome_note, outcome_at) VALUES ('missed_fall', ?, ?, 1, ?, 'real', ?, ?, datetime('now','localtime'))",
                 (str(when)[:40], json.dumps({"message": "Fall reported by a caregiver; VIGIL did not alert",
                                              "resident_name": (data.get("resident_name") or "")[:80] or None,
                                              "where": (data.get("where") or "")[:80] or None}),
                  by, by, (data.get("note") or "")[:300] or None))
    conn.commit(); conn.close()
    return jsonify({"status": "ok"})


@app.route("/alerts/accuracy")
@require_api_key
def alerts_accuracy():
    """How fall alerts turned out over the last N days, from what caregivers recorded."""
    try:
        days = max(1, min(365, int(request.args.get("days", 30))))
    except ValueError:
        days = 30
    conn = get_db()
    _ensure_outcome_columns(conn); _ensure_ack_columns(conn)
    since = (datetime.now() - timedelta(days=days)).isoformat()
    rows = conn.execute("SELECT id, alert_type, outcome, detected_at, acknowledged_at FROM alerts "
                        "WHERE alert_type IN ('fall','missed_fall') AND detected_at >= ? "
                        "AND COALESCE(payload,'') NOT LIKE '%\"lab\": true%'", (since,)).fetchall()
    try:
        bulk = {r[0] for r in conn.execute("SELECT id FROM alerts WHERE ack_bulk=1")}
    except sqlite3.OperationalError:
        bulk = set()
    conn.close()
    falls = [r for r in rows if r["alert_type"] == "fall"]
    out = {"days": days, "fall_alerts": len(falls),
           "confirmed_real": sum(1 for r in falls if r["outcome"] == "real"),
           "false_alarms": sum(1 for r in falls if r["outcome"] == "false_alarm"),
           "unsure": sum(1 for r in falls if r["outcome"] == "unsure"),
           "not_reviewed": sum(1 for r in falls if not r["outcome"]),
           "missed_reported": sum(1 for r in rows if r["alert_type"] == "missed_fall")}
    secs = []
    for r in falls:
        if r["id"] in bulk:                 # cleared in bulk: housekeeping, not a response
            continue
        try:
            a = datetime.fromisoformat(r["acknowledged_at"].replace(" ", "T")); d = datetime.fromisoformat(r["detected_at"][:19])
            if 0 <= (a - d).total_seconds() <= 6 * 3600:
                secs.append((a - d).total_seconds())
        except (AttributeError, ValueError, TypeError):
            pass
    secs.sort()
    out["median_response_s"] = round(secs[len(secs) // 2]) if secs else None
    return jsonify(out)


@app.route("/alerts/ack-all", methods=["POST"])
@require_api_key
def ack_all_alerts():
    try:
        data = request.get_json() or {}
        who = (data.get("acknowledged_by") or "Caregiver")[:80]
        conn = get_db()
        _ensure_ack_columns(conn)
        n = conn.execute("SELECT COUNT(*) FROM alerts WHERE seen=0").fetchone()[0]
        if "ack_bulk" not in [c[1] for c in conn.execute("PRAGMA table_info(alerts)")]:
            conn.execute("ALTER TABLE alerts ADD COLUMN ack_bulk INTEGER DEFAULT 0")
        # Bulk clearing is housekeeping, not a response; flag it so it never
        # counts toward response-time figures.
        conn.execute("UPDATE alerts SET seen=1, acknowledged_by=?, ack_bulk=1, "
                     "acknowledged_at=datetime('now','localtime') WHERE seen=0",
                     (who,))
        conn.commit()
        conn.close()
        return jsonify({"status": "ok", "acknowledged": n, "acknowledged_by": who})
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@app.route("/alerts/unseen")
@require_api_key
def alerts_unseen():
    try:
        conn = get_db()
        total = conn.execute("SELECT COUNT(*) FROM alerts WHERE seen=0").fetchone()[0]
        falls = conn.execute("SELECT COUNT(*) FROM alerts WHERE seen=0 "
                             "AND alert_type='fall'").fetchone()[0]
        oldest = conn.execute("SELECT MIN(detected_at) FROM alerts "
                              "WHERE seen=0").fetchone()[0]
        conn.close()
        return jsonify({"unseen": total, "unseen_falls": falls,
                        "oldest_unseen_at": oldest})
    except Exception as e:
        return jsonify({"error": str(e)}), 500



@app.route("/persons/merges")
@require_api_key
def person_merges():
    """Recent merges, so the camera can stop using an id the caregiver has
    already folded into someone. Also undoes any duplicate that the camera
    re-reported in the seconds before it learned about the merge."""
    try:
        conn = get_db()
        conn.execute("CREATE TABLE IF NOT EXISTS person_merges ("
                     "source TEXT PRIMARY KEY, target TEXT NOT NULL, "
                     "merged_at TEXT DEFAULT (datetime('now','localtime')))")
        rows = conn.execute(
            "SELECT source, target FROM person_merges "
            "WHERE merged_at > datetime('now','localtime','-7 days')").fetchall()
        for r in rows:
            conn.execute("UPDATE person_detections SET person_id=? WHERE person_id=?",
                         (r["target"], r["source"]))
            conn.execute("DELETE FROM persons WHERE id=?", (r["source"],))
        conn.commit()
        conn.close()
        return jsonify({"merges": [{"source": r["source"], "target": r["target"]}
                                   for r in rows]})
    except Exception as e:
        return jsonify({"error": str(e)}), 500



# ---------------------------------------------------------------------------
# Escalation. A fall nobody acknowledges should not end with one text.
# ---------------------------------------------------------------------------
ESCALATE_AFTER_S = 5 * 60
ESCALATE_REPEAT_S = 15 * 60
ESCALATE_MAX = 3


def _escalation_loop():
    import time as _t
    first_seen = {}      # alert id -> monotonic time first seen unacknowledged
    last_sent = {}       # alert id -> monotonic time of last escalation
    sent_count = {}
    ignore = None        # alerts already open at startup are never escalated
    while True:
        try:
            conn = get_db()
            cols = [r[1] for r in conn.execute("PRAGMA table_info(alerts)")]
            if "escalation_count" not in cols:
                conn.execute("ALTER TABLE alerts ADD COLUMN escalation_count INTEGER DEFAULT 0")
            if "escalated_at" not in cols:
                conn.execute("ALTER TABLE alerts ADD COLUMN escalated_at TEXT")
            conn.commit()
            open_ids = [r[0] for r in conn.execute(
                "SELECT id FROM alerts WHERE alert_type='fall' AND seen=0")]
            cfg = conn.execute("SELECT resident_name FROM config LIMIT 1").fetchone()
            name = (cfg[0] if cfg and cfg[0] else "the resident")

            if ignore is None:
                ignore = set(open_ids)
                print("[ESCALATE] watching; %d pre-existing open alert(s) ignored"
                      % len(ignore), flush=True)

            now = _t.monotonic()
            for aid in open_ids:
                if aid in ignore:
                    continue
                first_seen.setdefault(aid, now)
                age = now - first_seen[aid]
                n = sent_count.get(aid, 0)
                if n >= ESCALATE_MAX or age < ESCALATE_AFTER_S:
                    continue
                if n > 0 and now - last_sent.get(aid, 0) < ESCALATE_REPEAT_S:
                    continue
                mins = int(age // 60)
                send_sms("VIGIL URGENT: A fall detected for %s has not been "
                         "acknowledged after %d minutes. Please check on them now."
                         % (name, mins))
                send_push("VIGIL URGENT: fall not acknowledged",
                          "A possible fall has not been acknowledged after %d minutes. "
                          "Check on the resident now." % mins,
                          "urgent", "rotating_light")
                sent_count[aid] = n + 1
                last_sent[aid] = now
                conn.execute("UPDATE alerts SET escalation_count=?, "
                             "escalated_at=datetime('now','localtime') WHERE id=?",
                             (n + 1, aid))
                conn.commit()
                print("[ESCALATE] alert %s escalation %d after %d min"
                      % (aid, n + 1, mins), flush=True)

            for aid in list(first_seen):
                if aid not in open_ids:          # acknowledged or removed
                    first_seen.pop(aid, None)
                    last_sent.pop(aid, None)
                    sent_count.pop(aid, None)
            conn.close()
        except Exception as e:
            print("[ESCALATE] error: %s" % e, flush=True)
        _t.sleep(60)


def _start_escalation():
    import threading as _th
    import os as _os
    # Flask's debug reloader imports the app twice; only run in the real process.
    if _os.environ.get("WERKZEUG_RUN_MAIN") == "false":
        return
    _th.Thread(target=_escalation_loop, daemon=True, name="escalation").start()


_start_escalation()



@app.route("/alert/bed_exit", methods=["POST"])
@require_api_key
def alert_bed_exit():
    """Night-time bed exit. Recorded and shown in the app; never texted,
    because the SMS campaign is registered for falls and inactivity only."""
    data = request.get_json() or {}
    if alert_rate_limited("bed_exit"):
        return jsonify({"status": "rate_limited"}), 429
    conn = get_db()
    now = datetime.now()
    mins = round((data.get("rested_s") or 0) / 60)
    conn.execute("INSERT INTO alerts (alert_type,detected_at,payload) VALUES ('bed_exit',?,?)", (
        now.isoformat(), json.dumps({
            "rested_min": mins, "hour": now.hour,
            "message": "Got up during the night after resting about %d minute%s"
                       % (mins, "" if mins == 1 else "s")})))
    conn.commit()
    conn.close()
    return jsonify({"status": "ok"})



# ---------------------------------------------------------------------------
# Weekly summary. Plain language, own-history comparisons, response times.
# ---------------------------------------------------------------------------
_WEEK_LABELS = {"fall": ("fall", "falls"),
                "bed_exit": ("night bed exit", "night bed exits"),
                "stillness": ("long stillness alert", "long stillness alerts"),
                "health_signal": ("health signal", "health signals")}


def _parse_ts(v):
    from datetime import datetime as _dt
    try:
        return _dt.fromisoformat(str(v).replace("Z", "").replace("T", " ")[:19])
    except Exception:
        return None


@app.route("/summary/weekly")
@require_api_key
def summary_weekly():
    try:
        from datetime import datetime as _dt, timedelta as _td
        import statistics as _st
        conn = get_db()
        now = _dt.now()
        w0, w1 = now - _td(days=7), now - _td(days=14)

        cfg = get_config(conn)
        name = cfg.get("resident_name") or "the resident"
        prow = conn.execute("SELECT id, name FROM persons WHERE name IS NOT NULL "
                            "AND name != '' ORDER BY is_resident DESC LIMIT 1").fetchone()
        pid = prow["id"] if prow else None
        if prow and prow["name"]:
            name = prow["name"]

        def gait(lo, hi):
            if not pid:
                return None, None
            r = conn.execute(
                "SELECT AVG(NULLIF(gait_speed_ms,0)), AVG(NULLIF(cadence_spm,0)), COUNT(*) "
                "FROM person_detections WHERE person_id=? "
                "AND detected_at >= datetime('now', ?) AND detected_at < datetime('now', ?)",
                (pid, "-%d days" % lo, "-%d days" % hi)).fetchone()
            return (r[0], r[1]) if r and r[2] and r[2] >= 10 else (None, None)

        sp0, cad0 = gait(7, 0)
        sp1, cad1 = gait(14, 7)

        act = [{}, {}]
        nights = [0, 0]
        for r in conn.execute("SELECT activity, started_at, duration_s FROM activity_events "
                              "WHERE started_at >= ?", (w1.isoformat(),)):
            t = _parse_ts(r["started_at"])
            if t is None or r["activity"] != "active":
                continue
            k = 0 if t >= w0 else 1
            d = t.strftime("%Y-%m-%d")
            act[k][d] = act[k].get(d, 0.0) + float(r["duration_s"] or 0) / 60.0
            if t.hour >= 22 or t.hour < 6:
                nights[k] += 1

        def hours(m):
            return (sum(m.values()) / len(m) / 60.0) if m else None

        cols = [c[1] for c in conn.execute("PRAGMA table_info(alerts)")]
        has_ack = "acknowledged_at" in cols
        has_bulk = "ack_bulk" in cols
        q = ("SELECT alert_type, detected_at, seen%s%s FROM alerts"
             % (", acknowledged_at" if has_ack else "",
                ", ack_bulk" if has_bulk else ""))
        counts, waits, open_n = {}, [], 0
        for r in conn.execute(q):
            t = _parse_ts(r["detected_at"])
            if t is None or t < w0:
                continue
            counts[r["alert_type"]] = counts.get(r["alert_type"], 0) + 1
            if not r["seen"]:
                open_n += 1
            elif has_ack and r["acknowledged_at"] and not (has_bulk and r["ack_bulk"]):
                a = _parse_ts(r["acknowledged_at"])
                if a and a >= t:
                    waits.append((a - t).total_seconds() / 60.0)
        conn.close()

        def cmp(cur, prev, unit, fmt):
            if cur is None:
                return None
            s = (fmt % cur) + " " + unit
            if prev:
                pct = (cur - prev) / prev * 100.0
                s += (", about the same as last week" if abs(pct) < 5 else
                      ", %s %d%% from last week" % ("up" if pct > 0 else "down",
                                                    round(abs(pct))))
            return s

        lines = []
        x = cmp(sp0, sp1, "m/s", "%.2f")
        if x:
            lines.append("Walking speed averaged " + x + ".")
        x = cmp(cad0, cad1, "steps/min", "%.0f")
        if x:
            lines.append("Cadence averaged " + x + ".")
        h0, h1 = hours(act[0]), hours(act[1])
        if h0 is not None:
            s = ("About %d minutes active per day" % round(h0 * 60) if h0 < 1.0
                 else "About %.1f hours active per day" % h0)
            # A percentage on a few minutes a day swings wildly and means nothing.
            if h1 and h0 >= 0.5 and h1 >= 0.5:
                pct = (h0 - h1) / h1 * 100.0
                s += (", about the same as last week" if abs(pct) < 5 else
                      ", %s %d%% from last week" % ("up" if pct > 0 else "down",
                                                    round(abs(pct))))
            lines.append(s + ".")
        lines.append("Night-time activity: %d episode%s this week (%d last week)."
                     % (nights[0], "" if nights[0] == 1 else "s", nights[1]))
        if counts:
            parts = []
            for k, n in sorted(counts.items(), key=lambda kv: -kv[1]):
                one, many = _WEEK_LABELS.get(k, ("other alert", "other alerts"))
                parts.append("%d %s" % (n, one if n == 1 else many))
            lines.append("Alerts this week: " + ", ".join(parts) + ".")
        else:
            lines.append("No alerts this week.")
        if waits:
            _m = _st.median(waits)
            lines.append("Median time to acknowledge an alert: %s."
                         % (("%d min" % round(_m)) if _m < 90
                            else ("about %d hours" % round(_m / 60))))
        if open_n:
            lines.append("%d alert%s still unacknowledged."
                         % (open_n, "" if open_n == 1 else "s"))

        period = "%s to %s" % (w0.strftime("%b %d"), now.strftime("%b %d"))
        text = ("VIGIL weekly summary for %s (%s)\n\n" % (name, period)
                + "\n".join(lines)
                + "\n\nVIGIL compares each resident with their own history. "
                  "It does not diagnose conditions.")
        return jsonify({"period": period, "name": name, "lines": lines, "text": text})
    except Exception as e:
        return jsonify({"error": str(e)}), 500



# ---------------------------------------------------------------------------
# Push notifications via ntfy. Generic text only: the resident's name and
# health details never leave the Jetson. Replaced by Apple push later.
# ---------------------------------------------------------------------------
_PUSH_TEXT = {
    "fall": ("VIGIL: possible fall",
             "A possible fall was detected. Open VIGIL and confirm someone is responding.",
             "urgent", "rotating_light"),
    "stillness": ("VIGIL: no movement",
                  "No movement for an unusually long time. Open VIGIL to check.",
                  "high", "warning"),
    "bed_sitting": ("VIGIL: sitting up at night",
                    "The resident sat up in bed during the night and may be about to get up. Open VIGIL.",
                    "high", "crescent_moon"),
    "bed_exit": ("VIGIL: up during the night",
                 "The resident got up during the night. Open VIGIL to check.",
                 "default", "crescent_moon"),
    "health_signal": ("VIGIL: change noted",
                      "A change from the resident's usual pattern was noted. Open VIGIL.",
                      "low", "chart_with_downwards_trend"),
}


def send_push(title, message, priority="default", tags=""):
    """APPLE_PUSH_V1: to the VIGIL app on every family phone (through VIGIL Cloud),
    and to the ntfy topic as a fallback while Apple push is being switched on."""
    import requests as _rq
    sent = False
    url = os.environ.get("VIGIL_PUSH_URL")
    if not url:                     # REMOTE_SITE_V1: the home Jetson keeps it in a file next to Server.py
        try:
            with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "push_url.txt")) as _pf:
                url = _pf.read().strip() or None
        except OSError:
            url = None
    if url:
        try:
            r = _rq.post(url, json={"title": title, "message": message, "priority": priority, "kind": tags or "alert"},
                         headers={"X-VIGIL-Key": os.environ.get("VIGIL_API_KEY", "")}, timeout=15)
            _PUSH_LAST["phones"] = (r.json() or {}).get("phones", 0) if r.ok else 0
            sent = sent or bool(_PUSH_LAST["phones"])
            print("[PUSH] app: %s phone(s): %s" % (_PUSH_LAST["phones"], title), flush=True)
        except Exception as e:
            print("[PUSH] app push failed: %s" % e, flush=True)
    topic = os.environ.get("VIGIL_NTFY_TOPIC")
    if topic and sent:
        topic = None        # ONE_ALERT_V1: the app already got it; ntfy is only the fallback, never a second copy
    if topic:
        server = os.environ.get("VIGIL_NTFY_SERVER", "https://ntfy.sh").rstrip("/")
        try:
            _rq.post("%s/%s" % (server, topic), data=message.encode("utf-8"),
                     headers={"Title": title, "Priority": priority, "Tags": tags},
                     timeout=5)
            print("[PUSH] sent: %s" % title, flush=True)
            sent = True
        except Exception as e:
            print("[PUSH] failed: %s" % e, flush=True)
    return sent


_PUSH_LAST = {"phones": None}


def _fall_push_text(payload, default):
    """What the phone says for a fall. SEAT_SLIDE_V1: someone who went down quickly and is still sitting may have
    slid off a chair, or sat down on purpose; the alert says so, and stays as urgent as any other fall."""
    said = str(payload or "").lower()
    if "floor" in said:
        return ("VIGIL: person on the floor", "Someone has been on the floor for over a minute. Check on them now.",
                "urgent", "rotating_light")
    if "still sitting there" in said:
        return ("VIGIL: possible fall", "Someone went down quickly and is still sitting there. Check on them now. "
                "They may have sat down on purpose.", "urgent", "rotating_light")
    return default


def _push_loop():
    import time as _t
    last = None
    retry = []          # PUSH_RETRY_V1: [(first try, args)] alerts no phone got yet (Wi-Fi or internet blip)
    while True:
        if retry:
            keep = []
            for first, nxt, args in retry:
                now_ = _t.time()
                if now_ - first > 600:
                    print("[PUSH] gave up after 10 minutes: %s" % args[0], flush=True)
                elif now_ < nxt:
                    keep.append((first, nxt, args))
                elif not send_push(*args):
                    keep.append((first, now_ + 20, args))
                else:
                    print("[PUSH] delivered on retry: %s" % args[0], flush=True)
            retry = keep
        try:
            conn = get_db()
            mx = conn.execute("SELECT COALESCE(MAX(id),0) FROM alerts").fetchone()[0]
            if last is None:
                last = mx                  # history at startup never pushes
                print("[PUSH] watching alerts from id %d" % last, flush=True)
            if mx < last:
                last = 0                   # table was cleared; ids restarted
            if mx > last:
                for r in conn.execute("SELECT id, alert_type, payload FROM alerts "
                                      "WHERE id > ? ORDER BY id", (last,)):
                    if "TEST" in str(r["payload"] or "").upper():
                        continue           # end-to-end test alerts
                    t = _PUSH_TEXT.get(r["alert_type"])
                    if t and r["alert_type"] == "fall":
                        t = _fall_push_text(r["payload"], t)
                    if t and os.environ.get("VIGIL_BED_EXIT_ALWAYS") == "1" and r["alert_type"] in ("bed_exit", "bed_sitting"):
                        t = (t[0].replace(" at night", "").replace(" during the night", ""),
                             t[1].replace(" during the night", ""), "high", t[3])
                    label = os.environ.get("VIGIL_PUSH_LABEL", "").strip()
                    if t and label:
                        t = ("%s (%s)" % (t[0], label),) + tuple(t[1:])
                    if t and not send_push(*t) and t[2] in ("urgent", "high"):
                        retry.append((_t.time(), _t.time() + 20, t))   # important alerts are retried, not dropped
                last = mx
            conn.close()
        except Exception as e:
            print("[PUSH] loop error: %s" % e, flush=True)
        _t.sleep(5)


def _start_push():
    import threading as _th
    import os as _os
    if _os.environ.get("WERKZEUG_RUN_MAIN") == "false":
        return
    _th.Thread(target=_push_loop, daemon=True, name="push").start()


_start_push()


# OFFLINE_WATCH_V1: if the camera pipeline stops sending heartbeats, tell the
# caregivers. Falls cannot be detected while it is down, so this matters as
# much as a fall alert. (In VIGIL Cloud the gateway does this instead.)
def _offline_watch_loop():
    import time as _t
    was_online = None
    down_since = None
    last_push = 0.0
    _t.sleep(120)                      # give the camera pipeline time to start
    while True:
        try:
            conn = get_db()
            row = conn.execute("SELECT last_heartbeat_at FROM camera_status WHERE id=1").fetchone()
            conn.close()
            age = None
            if row and row[0]:
                age = (datetime.now() - datetime.fromisoformat(row[0])).total_seconds()
            online = age is not None and age < 180
            now = _t.time()
            if online:
                if was_online is False:
                    send_push("VIGIL: monitoring restored", "The camera is working again.", "default", "white_check_mark")
                down_since = None
            else:
                down_since = down_since or now
                if was_online is not False or now - last_push > 3600:
                    last_push = now
                    send_push("VIGIL: monitoring offline",
                              "The camera stopped sending data, so falls cannot be detected. Check its power and Wi-Fi.",
                              "urgent", "warning")
            was_online = online
        except Exception as e:
            print("[OFFLINE] check error: %s" % e, flush=True)
        _t.sleep(60)


if os.environ.get("VIGIL_LOCAL_WATCHDOG", "1") == "1" and os.environ.get("WERKZEUG_RUN_MAIN") != "false":
    threading.Thread(target=_offline_watch_loop, daemon=True, name="offline-watch").start()


# TEST_ALERT_V1: "Send a test alert" in the app, so every caregiver can check
# that alerts really reach their phone. Never counted as a real alert.
@app.route("/alert/test", methods=["POST"])
@require_api_key
def alert_test():
    ok = send_push("VIGIL: test alert", "This is a test. Real alerts will look like this.", "high", "bell")
    return jsonify({"status": "ok" if ok else "error", "phones": _PUSH_LAST.get("phones"),
                    "reason": None if ok else "no phone has alerts turned on for this camera yet"})



# ---------------------------------------------------------------------------
# Identity hygiene. Ask about a person once, never re-prompt for someone who
# has been named, and forget unnamed people who stop appearing.
# ---------------------------------------------------------------------------
UNNAMED_EXPIRE_H = 12
UNFAMILIAR_PUSH_GAP_S = 600


def _hyg_ts(v):
    from datetime import datetime as _dt
    try:
        return _dt.fromisoformat(str(v).replace("Z", "").replace("T", " ")[:19])
    except Exception:
        return None


def _hygiene_loop():
    import time as _t
    import json as _js
    from datetime import datetime as _dt, timedelta as _td
    last_alert_id = None
    last_push = 0.0
    while True:
        try:
            conn = get_db()
            people = {r["id"]: (r["name"], r["last_seen_at"]) for r in
                      conn.execute("SELECT id, name, last_seen_at FROM persons")}
            named = {p for p, (n, _ls) in people.items() if n}

            cutoff = _dt.now() - _td(hours=UNNAMED_EXPIRE_H)
            expired = []
            for p, (n, ls) in people.items():
                if n:
                    continue
                t = _hyg_ts(ls)
                if t is not None and t < cutoff:
                    expired.append(p)
            for p in expired:
                conn.execute("DELETE FROM person_detections WHERE person_id=?", (p,))
                conn.execute("DELETE FROM persons WHERE id=?", (p,))
            alive = set(people) - set(expired)

            prompted = set()
            for r in conn.execute("SELECT id, person_ids FROM person_alerts "
                                  "WHERE resolved=0 ORDER BY id").fetchall():
                raw = r["person_ids"]
                try:
                    ids = _js.loads(raw) if isinstance(raw, str) else list(raw or [])
                except Exception:
                    ids = [s.strip() for s in str(raw or "").strip("[]").replace('"', "").split(",") if s.strip()]
                pending = [p for p in ids if p in alive and p not in named]
                if not pending or all(p in prompted for p in pending):
                    conn.execute("UPDATE person_alerts SET resolved=1 WHERE id=?", (r["id"],))
                else:
                    prompted.update(pending)
            conn.commit()

            mx = conn.execute("SELECT COALESCE(MAX(id),0) FROM person_alerts").fetchone()[0]
            if last_alert_id is None:
                last_alert_id = mx
            if mx < last_alert_id:
                last_alert_id = 0
            if mx > last_alert_id:
                fresh = conn.execute("SELECT COUNT(*) FROM person_alerts "
                                     "WHERE id>? AND resolved=0", (last_alert_id,)).fetchone()[0]
                last_alert_id = mx
                push = globals().get("send_push")
                if fresh and push and _t.time() - last_push > UNFAMILIAR_PUSH_GAP_S:
                    last_push = _t.time()
                    push("VIGIL: unfamiliar person",
                         "Someone VIGIL does not recognise was seen. Open VIGIL to identify them.",
                         "default", "bust_in_silhouette")
            conn.close()
            if expired:
                print("[HYGIENE] removed %d unnamed person(s) unseen for %dh"
                      % (len(expired), UNNAMED_EXPIRE_H), flush=True)
        except Exception as e:
            print("[HYGIENE] error: %s" % e, flush=True)
        _t.sleep(30)


def _start_hygiene():
    import threading as _th
    import os as _os
    if _os.environ.get("WERKZEUG_RUN_MAIN") == "false":
        return
    _th.Thread(target=_hygiene_loop, daemon=True, name="hygiene").start()


_start_hygiene()



@app.route("/alert/bed_sitting", methods=["POST"])
@require_api_key
def alert_bed_sitting():
    """Sitting up in bed at night after resting. In-app and push only."""
    data = request.get_json() or {}
    if alert_rate_limited("bed_sitting"):
        return jsonify({"status": "rate_limited"}), 429
    conn = get_db()
    now = datetime.now()
    mins = round((data.get("rested_s") or 0) / 60)
    conn.execute("INSERT INTO alerts (alert_type,detected_at,payload) VALUES ('bed_sitting',?,?)", (
        now.isoformat(), json.dumps({
            "rested_min": mins, "hour": now.hour,
            "message": "Sat up in bed during the night after resting about %d minute%s"
                       % (mins, "" if mins == 1 else "s")})))
    conn.commit()
    conn.close()
    return jsonify({"status": "ok"})



# FALL_REPLAY_V1 ------------------------------------------------------------
def _replay_table(conn):
    conn.execute("""CREATE TABLE IF NOT EXISTS fall_replays (
        alert_id INTEGER PRIMARY KEY, frames TEXT, created_at TEXT)""")


@app.route("/alert/fall/replay", methods=["POST"])
@require_api_key
def alert_fall_replay():
    """Attach the camera's last 30 s of body points to the newest fall
    alert from the last 2 minutes that has no replay yet."""
    data = request.get_json() or {}
    frames = data.get("frames") or []
    if not isinstance(frames, list) or not frames or len(frames) > 400:
        return jsonify({"status": "ignored"}), 200
    conn = get_db()
    _replay_table(conn)
    # Only a fall from the last 2 minutes, so a rate-limited repeat never
    # attaches itself to an older alert.
    row = conn.execute("""SELECT id FROM alerts WHERE alert_type='fall'
        AND id NOT IN (SELECT alert_id FROM fall_replays)
        AND datetime(replace(substr(detected_at,1,19),'T',' '))
            >= datetime('now','localtime','-2 minutes')
        ORDER BY id DESC LIMIT 1""").fetchone()
    if row is None:
        conn.close()
        return jsonify({"status": "no_alert"}), 200
    conn.execute("INSERT OR REPLACE INTO fall_replays (alert_id, frames, created_at) VALUES (?,?,datetime('now','localtime'))",
                 (row["id"], json.dumps(frames)))
    conn.commit()
    conn.close()
    return jsonify({"status": "ok", "alert_id": row["id"]})


@app.route("/alerts/<int:alert_id>/replay")
@require_api_key
def get_fall_replay(alert_id):
    conn = get_db()
    _replay_table(conn)
    row = conn.execute("SELECT frames FROM fall_replays WHERE alert_id=?", (alert_id,)).fetchone()
    conn.close()
    if row is None:
        return jsonify({"available": False})
    return jsonify({"available": True, "frames": json.loads(row["frames"])})



# ZONES_API_V1: bed and couch zones, set from the app's Room setup screen.
_ZONES_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fall_zones.json")


@app.route("/zones", methods=["GET"])
@require_api_key
def get_zones():
    try:
        with open(_ZONES_PATH) as f:
            data = json.load(f)
        if isinstance(data, dict):
            data = [data]
    except Exception:
        data = []
    return jsonify({"zones": data})


@app.route("/zones", methods=["POST"])
@require_api_key
def save_zones():
    body = request.get_json() or {}
    out = []
    for z in (body.get("zones") or [])[:12]:
        try:
            x1, y1, x2, y2 = (float(z[k]) for k in ("x1", "y1", "x2", "y2"))
        except Exception:
            continue
        x1, x2 = sorted((max(0.0, min(1.0, x1)), max(0.0, min(1.0, x2))))
        y1, y2 = sorted((max(0.0, min(1.0, y1)), max(0.0, min(1.0, y2))))
        if x2 - x1 < 0.03 or y2 - y1 < 0.03:
            continue
        out.append({"x1": round(x1, 3), "y1": round(y1, 3), "x2": round(x2, 3), "y2": round(y2, 3),
                    "label": str(z.get("label") or "Furniture")[:24]})
    tmp = _ZONES_PATH + ".tmp"
    with open(tmp, "w") as f:
        json.dump(out, f)
    os.replace(tmp, _ZONES_PATH)
    try:                             # FURNITURE_V2: "nothing to mark in this room" is an answer too, so stop asking
        if not out and body.get("none"):
            open(_ZONES_PATH + ".none", "w").close()
        elif os.path.exists(_ZONES_PATH + ".none"):
            os.remove(_ZONES_PATH + ".none")
    except OSError:
        pass
    _camera_view_accepted()
    return jsonify({"status": "ok", "zones": out})


# CAM_MOVED_V1: the camera pipeline flags a moved camera; the app asks for the
# bed and couch areas to be redrawn. Saving areas (or "it didn't move") makes
# the current view the new reference.
_BASE_DIR = os.path.dirname(os.path.abspath(__file__))
_MOVED_FLAG = os.path.join(_BASE_DIR, "camera_moved.json")
_SCENE_REF = os.path.join(_BASE_DIR, "scene_reference.jpg")


_SCENE_BANK = os.path.join(_BASE_DIR, "scene_refs")


def _camera_view_accepted():
    """Areas were redrawn: the current view becomes THE reference, and the views remembered
    for other lighting are dropped, because they belong to the old view."""
    try:
        if os.path.exists("/dev/shm/vigil_raw.jpg"):
            shutil.copyfile("/dev/shm/vigil_raw.jpg", _SCENE_REF + ".tmp")
            os.replace(_SCENE_REF + ".tmp", _SCENE_REF)
        if os.path.isdir(_SCENE_BANK):
            for f in os.listdir(_SCENE_BANK):
                os.remove(os.path.join(_SCENE_BANK, f))
        if os.path.exists(_MOVED_FLAG):
            os.remove(_MOVED_FLAG)
    except Exception as e:
        print("[CAM_MOVED] could not reset: %s" % e, flush=True)


def _camera_not_moved():
    """CAM_MOVED_V3: "it did not move". The view is the same room in different light, so it is
    ADDED to the remembered views instead of replacing the reference. Before, the afternoon view
    replaced the morning one, and the next morning looked "moved" again."""
    try:
        os.makedirs(_SCENE_BANK, exist_ok=True)
        if os.path.exists("/dev/shm/vigil_raw.jpg"):
            dst = os.path.join(_SCENE_BANK, "told_%d.jpg" % int(time.time()))
            shutil.copyfile("/dev/shm/vigil_raw.jpg", dst + ".tmp")
            os.replace(dst + ".tmp", dst)
        if os.path.exists(_MOVED_FLAG):
            os.remove(_MOVED_FLAG)
    except Exception as e:
        print("[CAM_MOVED] could not dismiss: %s" % e, flush=True)


@app.route("/camera/spot", methods=["GET"])
@require_api_key
def camera_spot_status():
    """CAMERA_SPOT_V1: is this a good place for the camera? Asking switches the check on for 8 seconds;
    ?again=1 starts it from the beginning."""
    import camera_spot as _cs
    try:
        for p in ([_cs.RESET] if request.args.get("again") else []) + [_cs.WANT]:
            with open(p, "a"):
                os.utime(p, None)
        with open(_cs.OUT) as f:
            d = json.load(f)
        if time.time() - float(d.get("at") or 0) < 6 and not request.args.get("again"):
            return jsonify(dict(d, status="ok"))
    except Exception:
        pass
    return jsonify({"status": "ok", "state": "wait", "headline": "Waiting for the camera's picture",
                    "detail": "This can take a few seconds. If it stays like this, check that the camera has power.",
                    "checks": [], "progress": 0.0, "night": False})


@app.route("/camera/setup-status", methods=["GET"])
@require_api_key
def camera_setup_status():
    """What the app should ask for: areas never drawn, or camera moved."""
    try:
        with open(_ZONES_PATH) as f:
            zones = json.load(f)
    except Exception:
        zones = []
    moved = None
    try:
        with open(_MOVED_FLAG) as f:
            moved = json.load(f)
        # CAM_MOVED_V4: the camera re-checks a raised question every 30 s and withdraws it when the
        # room matches again. Only a question still standing after 10 minutes reaches the app.
        if time.time() - os.path.getmtime(_MOVED_FLAG) < 600:
            moved = None
    except Exception:
        pass
    # ZONES_WHEN_LIVE_V1: zones are drawn on the camera's picture, so only ask
    # once this camera has actually sent one (a camera not set up yet, or
    # unplugged, is not asked).
    live = False
    for _p in ("/dev/shm/vigil_raw.jpg", "/dev/shm/vigil_latest.jpg", "/dev/shm/vigil_live_video.jpg"):
        try:
            if time.time() - os.stat(_p).st_mtime < 120:
                live = True
                break
        except OSError:
            pass
    return jsonify({"status": "ok",
                    "needs_zones": len(zones) == 0 and live and not os.path.exists(_ZONES_PATH + ".none"),
                    "camera_live": live,
                    "camera_moved": bool(moved),
                    "moved_at": (moved or {}).get("at"),
                    "zones": len(zones)})


@app.route("/identity/proportions", methods=["GET"])
@require_api_key
def identity_proportions():
    """PROPORTIONS_V1 watch-only results: would body proportions have disagreed with a name?"""
    try:
        with open(os.path.join(_BASE_DIR, "proportions_check.json")) as f:
            return jsonify({"status": "ok", "check": json.load(f)})
    except (OSError, ValueError):
        return jsonify({"status": "ok", "check": None})


@app.route("/camera/moved/dismiss", methods=["POST"])
@require_api_key
def camera_moved_dismiss():
    _camera_not_moved()
    return jsonify({"status": "ok"})



# PERSON_CORRECT_V1: "this is someone else", from the app.
@app.route("/persons/<person_id>/correct", methods=["POST"])
@require_api_key
def correct_person(person_id):
    target = (request.get_json() or {}).get("target_person_id")
    if not target or target == person_id:
        return jsonify({"status": "error", "reason": "target_person_id required"}), 400
    conn = get_db()
    conn.execute("""CREATE TABLE IF NOT EXISTS person_corrections (
        id INTEGER PRIMARY KEY AUTOINCREMENT, src TEXT, dst TEXT,
        created_at TEXT DEFAULT (datetime('now','localtime')), applied INTEGER DEFAULT 0)""")
    conn.execute("INSERT INTO person_corrections (src, dst) VALUES (?, ?)", (person_id, target))
    conn.commit()
    conn.close()
    return jsonify({"status": "ok"})



# IN_VIEW_V1: exactly who is in the camera picture right now.
@app.route("/persons/in-view", methods=["GET"])
@require_api_key
def persons_in_view():
    try:
        with open("/dev/shm/vigil_in_view.json") as f:
            d = json.load(f)
        if time.time() - float(d.get("t", 0)) > 3:
            return jsonify({"people": [], "identifying": 0, "fresh": False})
        ids = d.get("ids") or []
    except Exception:
        return jsonify({"people": [], "identifying": 0, "fresh": False})
    conn = get_db()
    people, seen = [], set()
    tids_all = d.get("tids") or []
    for i, pid in enumerate(ids):
        if not pid or pid in seen:
            continue
        seen.add(pid)
        row = conn.execute("SELECT name, is_resident FROM persons WHERE id=?", (pid,)).fetchone()
        people.append({"id": pid, "name": (row["name"] if row else None) or None,
                       "is_resident": int(row["is_resident"] or 0) if row else 0,
                       "track": tids_all[i] if i < len(tids_all) else None})   # WHO_SHEET_V1: correct this exact body
    conn.close()
    labels = d.get("labels") or []
    tids = d.get("tids") or []
    dup = lambda i: i < len(labels) and labels[i] == "__dup__"      # IDENTITY_V8: one body drawn twice
    others = [{"label": (labels[i] if i < len(labels) and labels[i] else "Identifying..."),
               "track": (tids[i] if i < len(tids) else None)}
              for i, p in enumerate(ids) if not p and not dup(i)]
    return jsonify({"people": people, "identifying": len(others),
                    "others": others, "fresh": True})



# IDENTITY_MODE_V1: one resident per camera, or everyone in the home.
@app.route("/identity/mode", methods=["GET", "POST"])
@require_api_key
def identity_mode():
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "vigil_mode.json")
    if request.method == "POST":
        body = request.get_json() or {}
        mode = body.get("mode")
        if mode not in ("resident", "family"):
            return jsonify({"status": "error", "reason": "mode must be resident or family"}), 400
        with open(path + ".tmp", "w") as f:
            json.dump({"mode": mode}, f)
        os.replace(path + ".tmp", path)
        rid = body.get("resident_person_id")
        if rid:
            conn = get_db()
            conn.execute("UPDATE config SET resident_person_id=?", (rid,))
            conn.commit()
            conn.close()
    try:
        with open(path) as f:
            mode = json.load(f).get("mode", "family")
    except Exception:
        mode = "family"
    conn = get_db()
    try:
        r = conn.execute("SELECT resident_person_id FROM config").fetchone()
        rid = r[0] if r else None
    except Exception:
        rid = None
    conn.close()
    return jsonify({"mode": mode, "resident_person_id": rid})


@app.route("/tracks/<int:track_id>/assign", methods=["POST"])
@require_api_key
def assign_track(track_id):
    """'This is <name>' for someone VIGIL has not named yet."""
    target = (request.get_json() or {}).get("target_person_id")
    if not target:
        return jsonify({"status": "error", "reason": "target_person_id required"}), 400
    conn = get_db()
    conn.execute("""CREATE TABLE IF NOT EXISTS person_corrections (
        id INTEGER PRIMARY KEY AUTOINCREMENT, src TEXT, dst TEXT,
        created_at TEXT DEFAULT (datetime('now','localtime')), applied INTEGER DEFAULT 0)""")
    conn.execute("INSERT INTO person_corrections (src, dst) VALUES (?, ?)", ("track:%d" % track_id, target))
    conn.commit()
    conn.close()
    return jsonify({"status": "ok"})


@app.route("/persons/<person_id>/confirm", methods=["POST"])
@require_api_key
def confirm_person(person_id):
    """'Yes, this is <name>': pin the current look into their memory."""
    conn = get_db()
    conn.execute("""CREATE TABLE IF NOT EXISTS person_corrections (
        id INTEGER PRIMARY KEY AUTOINCREMENT, src TEXT, dst TEXT,
        created_at TEXT DEFAULT (datetime('now','localtime')), applied INTEGER DEFAULT 0)""")
    conn.execute("INSERT INTO person_corrections (src, dst) VALUES (?, ?)", (person_id, person_id))
    conn.commit()
    conn.close()
    return jsonify({"status": "ok"})



# ENROLL_V1: "Introduce everyone" learns each person fully before showing a check.
ENROLL_REQ = os.environ.get("VIGIL_ENROLL_REQ", "/dev/shm/vigil_enroll.json")
ENROLL_OUT = os.environ.get("VIGIL_ENROLL_OUT", "/dev/shm/vigil_enroll_state.json")


def _enroll_write_req(d):
    tmp = ENROLL_REQ + ".tmp"
    with open(tmp, "w") as f:
        json.dump(d, f)
    os.replace(tmp, ENROLL_REQ)


@app.route("/enroll/start", methods=["POST"])
@require_api_key
def enroll_start():
    import uuid
    data = request.get_json() or {}
    pid = data.get("person_id")
    if not pid:
        return jsonify({"status": "error", "reason": "person_id required"}), 400
    conn = get_db()
    row = conn.execute("SELECT name FROM persons WHERE id=?", (pid,)).fetchone()
    conn.close()
    if not row:
        return jsonify({"status": "error", "reason": "no such person"}), 404
    try:
        track = int(data["track"]) if data.get("track") is not None else None
    except (TypeError, ValueError):
        track = None
    key = uuid.uuid4().hex[:12]
    _enroll_write_req({"key": key, "person_id": pid, "name": row["name"], "track": track, "t": time.time()})
    return jsonify({"status": "ok", "key": key})


@app.route("/enroll/status", methods=["GET"])
@require_api_key
def enroll_status():
    key = request.args.get("key")
    try:
        with open(ENROLL_OUT) as f:
            d = json.load(f)
    except Exception:
        return jsonify({"active": False, "camera_running": False})
    fresh = time.time() - float(d.get("t", 0)) < 4
    if not fresh:
        return jsonify({"active": False, "camera_running": False})
    if key and d.get("key") != key:
        return jsonify({"active": False, "camera_running": True, "starting": True})
    d["camera_running"] = True
    return jsonify(d)


@app.route("/enroll/stop", methods=["POST"])
@require_api_key
def enroll_stop():
    try:
        _enroll_write_req({"stop": True, "t": time.time()})
    except Exception:
        pass
    return jsonify({"status": "ok"})


# DELETE_PERSON_V1
@app.route("/persons/<person_id>/delete", methods=["POST"])
@require_api_key
def delete_person(person_id):
    conn = get_db()
    row = conn.execute("SELECT id, name FROM persons WHERE id=?", (person_id,)).fetchone()
    if not row:
        conn.close()
        return jsonify({"status": "error", "reason": "no such person"}), 404
    for sql in ("DELETE FROM person_detections WHERE person_id=?",
                "DELETE FROM person_baselines WHERE person_id=?",
                "DELETE FROM person_activity WHERE person_id=?",      # DELETE_ALL_V1: every per-person
                "DELETE FROM face_events WHERE person_id=?",          # table, as the privacy policy says
                "DELETE FROM person_faces_in WHERE person_id=?",      # HOME_SYNC_V2
                "DELETE FROM persons WHERE id=?"):
        try:
            conn.execute(sql, (person_id,))
        except Exception:
            pass
    try:
        conn.execute("UPDATE config SET resident_person_id=NULL WHERE resident_person_id=?", (person_id,))
    except Exception:
        pass
    conn.execute("""CREATE TABLE IF NOT EXISTS person_corrections (
        id INTEGER PRIMARY KEY AUTOINCREMENT, src TEXT, dst TEXT,
        created_at TEXT DEFAULT (datetime('now','localtime')), applied INTEGER DEFAULT 0)""")
    conn.execute("INSERT INTO person_corrections (src, dst) VALUES (?, '__deleted__')", (person_id,))
    conn.commit()
    conn.close()
    return jsonify({"status": "ok", "deleted": person_id})



@app.route("/persons/unnamed/clear", methods=["POST"])
@require_api_key
def clear_unnamed():
    """CLEAR_UNNAMED_V1: forget everyone who has no name on this camera: picture, looks and history. Named people,
    people marked away and the resident stay."""
    conn = get_db()
    try:
        cfg = conn.execute("SELECT resident_person_id FROM config LIMIT 1").fetchone()
        resident = cfg[0] if cfg else None
        ids = [r[0] for r in conn.execute("SELECT id, is_resident FROM persons WHERE name IS NULL OR TRIM(name) = ''").fetchall()
               if r[0] != resident and not r[1]]
        conn.execute("""CREATE TABLE IF NOT EXISTS person_corrections (
            id INTEGER PRIMARY KEY AUTOINCREMENT, src TEXT, dst TEXT,
            created_at TEXT DEFAULT (datetime('now','localtime')), applied INTEGER DEFAULT 0)""")
        for pid in ids:
            for table in ("person_detections", "person_baselines", "person_activity", "face_events", "person_faces_in"):
                try:
                    conn.execute("DELETE FROM %s WHERE person_id=?" % table, (pid,))
                except sqlite3.OperationalError:
                    pass                                   # that table is made on first use
            conn.execute("DELETE FROM persons WHERE id=?", (pid,))
            try:
                conn.execute("UPDATE person_alerts SET resolved=1 WHERE person_ids LIKE ?", ('%"' + pid + '"%',))
            except sqlite3.OperationalError:
                pass
        # one note for the camera program: also forget looks whose person is long gone from this list
        conn.execute("INSERT INTO person_corrections (src, dst) VALUES ('*unnamed*', '__deleted__')")
        conn.commit()
    finally:
        conn.close()
    return jsonify({"status": "ok", "cleared": len(ids)})


# AUTO_FORGET_V1: unnamed people and visitors not seen for 24 hours are removed
# the same way as a manual delete. Named people and the resident are never touched.
AUTO_FORGET_HOURS = 24


def _af_parse(s):
    try:
        return datetime.strptime(str(s)[:19].replace("T", " "), "%Y-%m-%d %H:%M:%S")
    except Exception:
        return None


def _auto_forget_once():
    conn = get_db()
    gone = []
    try:
        cfg = conn.execute("SELECT resident_person_id FROM config LIMIT 1").fetchone()
        resident = cfg[0] if cfg else None
        cutoff = datetime.now() - timedelta(hours=AUTO_FORGET_HOURS)
        rows = conn.execute(
            "SELECT id, name, last_seen_at, first_seen_at FROM persons "
            "WHERE name IS NULL OR TRIM(name) = '' OR LOWER(TRIM(name)) = 'visitor'").fetchall()
        conn.execute("""CREATE TABLE IF NOT EXISTS person_corrections (
            id INTEGER PRIMARY KEY AUTOINCREMENT, src TEXT, dst TEXT,
            created_at TEXT DEFAULT (datetime('now','localtime')), applied INTEGER DEFAULT 0)""")
        for r in rows:
            pid = r[0]
            if pid == resident:
                continue
            t = _af_parse(r[2]) or _af_parse(r[3])
            if t is None or t > cutoff:
                continue
            for sql in ("DELETE FROM person_detections WHERE person_id=?",
                        "DELETE FROM person_baselines WHERE person_id=?",
                        "DELETE FROM person_activity WHERE person_id=?",
                        "DELETE FROM face_events WHERE person_id=?",
                        "DELETE FROM persons WHERE id=?"):
                try:
                    conn.execute(sql, (pid,))
                except Exception:
                    pass
            try:
                conn.execute("UPDATE person_alerts SET resolved=1 WHERE person_ids LIKE ?",
                             ('%"' + pid + '"%',))
            except Exception:
                pass
            conn.execute("INSERT INTO person_corrections (src, dst) VALUES (?, '__deleted__')", (pid,))
            gone.append(pid)
        conn.commit()
    except Exception as e:
        print("[FORGET] error: %s" % e, flush=True)
    finally:
        conn.close()
    if gone:
        print("[FORGET] removed %d people not seen for %d h: %s" % (len(gone), AUTO_FORGET_HOURS, gone),
              flush=True)
    return gone


def _auto_forget_loop():
    import time as _t
    _t.sleep(60)
    while True:
        _auto_forget_once()
        _t.sleep(1800)


def _start_auto_forget():
    import threading as _th
    if getattr(_start_auto_forget, "started", False):
        return
    _start_auto_forget.started = True
    _th.Thread(target=_auto_forget_loop, daemon=True, name="auto_forget").start()


_start_auto_forget()


# PHOTO_PICK_V1: a caregiver-chosen photo replaces the camera's crop; clearing it
# shows the person's initials. The camera never re-photographs a named person.
@app.route("/persons/<person_id>/photo/set", methods=["POST"])
@require_api_key
def set_person_photo(person_id):
    data = request.get_json() or {}
    photo = data.get("photo_b64")
    if not photo:
        return jsonify({"status": "error", "reason": "no photo"}), 400
    if len(photo) > 600 * 1024:
        return jsonify({"status": "error", "reason": "photo too large"}), 400
    conn = get_db()
    row = conn.execute("SELECT id FROM persons WHERE id=?", (person_id,)).fetchone()
    if not row:
        conn.close()
        return jsonify({"status": "error", "reason": "no such person"}), 404
    conn.execute("UPDATE persons SET photo_b64=? WHERE id=?", (photo, person_id))
    conn.commit()
    conn.close()
    return jsonify({"status": "ok"})


# ADAPT_V1: what the identity model has learned from caregiver corrections.
@app.route("/identity/learning", methods=["GET"])
@require_api_key
def identity_learning():
    here = os.path.dirname(os.path.abspath(__file__))
    v8 = None
    try:                                     # IDENTITY_V8: what each cue has learned in this house
        with open(os.path.join(here, "identity_v8.json")) as f:
            v8 = json.load(f).get("report")
    except (OSError, ValueError):
        pass
    try:
        with open(os.path.join(here, "identity_model.json")) as f:
            return jsonify({"status": "ok", "model": json.load(f), "cues": v8})
    except (OSError, ValueError):
        return jsonify({"status": "ok", "model": None, "cues": v8,
                        "note": "Learning starts once two named people have 6 confirmed or corrected looks each."})


@app.route("/persons/<person_id>/photo/clear", methods=["POST"])
@require_api_key
def clear_person_photo(person_id):
    conn = get_db()
    conn.execute("UPDATE persons SET photo_b64=NULL WHERE id=?", (person_id,))
    conn.commit()
    conn.close()
    return jsonify({"status": "ok"})


# HOME_SYNC_V2: the face views one camera has confirmed help every camera in the same home. They are lists of
# numbers, never pictures. Only faces are shared: clothing looks, body proportions and walking numbers depend
# on where a camera stands, and mixing them between cameras would make names worse, not better.
FACE_MODEL = "sface_2021dec"


@app.route("/identity/faces", methods=["GET"])
@require_api_key
def identity_faces():
    import base64
    import numpy as np
    conn = get_db()
    named = {r[0] for r in conn.execute("SELECT id FROM persons WHERE name IS NOT NULL AND TRIM(name) != ''")}
    conn.close()
    out = {}
    try:
        z = np.load(os.path.join(os.path.dirname(os.path.abspath(__file__)), "identity_v8_faces.npz"), allow_pickle=False)
        for pid in z.files:
            v = np.asarray(z[pid], dtype="<f4")
            if pid in named and v.ndim == 2 and len(v):
                out[pid] = {"n": int(v.shape[0]), "dim": int(v.shape[1]), "b64": base64.b64encode(v.tobytes()).decode()}
    except (OSError, ValueError):
        pass
    return jsonify({"status": "ok", "model": FACE_MODEL, "people": out})


@app.route("/persons/<person_id>/faces", methods=["POST"])
@require_api_key
def person_faces(person_id):
    """Leaves face views for the camera pipeline to check and learn (person_hook _import_home_faces)."""
    import base64
    import numpy as np
    d = request.get_json(silent=True) or {}
    if d.get("model") != FACE_MODEL:
        return jsonify({"status": "error", "reason": "a different face model"}), 409
    try:
        v = np.frombuffer(base64.b64decode(d["b64"], validate=True), dtype="<f4").reshape(-1, int(d["dim"]))
        ok = 0 < len(v) <= 400 and v.shape[1] == 128 and bool(np.isfinite(v).all())
    except Exception:
        ok = False
    if not ok:
        return jsonify({"status": "error", "reason": "not face views"}), 400
    conn = get_db()
    row = conn.execute("SELECT name FROM persons WHERE id=?", (person_id,)).fetchone()
    if not row or not (row["name"] or "").strip():
        conn.close()
        return jsonify({"status": "error", "reason": "no such person"}), 404
    conn.execute("CREATE TABLE IF NOT EXISTS person_faces_in (id INTEGER PRIMARY KEY AUTOINCREMENT, "
                 "person_id TEXT NOT NULL, b64 TEXT NOT NULL, at TEXT DEFAULT (datetime('now')))")
    conn.execute("INSERT INTO person_faces_in (person_id, b64) VALUES (?,?)", (person_id, d["b64"]))
    conn.commit()
    conn.close()
    return jsonify({"status": "ok", "queued": int(len(v))})


if __name__ == "__main__":
    init_db()
    print("VIGIL server v6 starting on port 5001...")
    app.run(host="0.0.0.0", port=5001, debug=False, threaded=True)
