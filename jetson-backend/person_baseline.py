"""
VIGIL Per-Person Baseline & Anomaly Job
Run nightly via cron (e.g. 3:00am, after Night_anamaly.py and
nightly_ml_classifier.py). Computes each NAMED person's personal
gait/posture baseline from their own history and flags yesterday, the
last finished day, or the last week when it is different from their own
usual (own_usual.py).

Usage:
  python3 person_baseline.py --dry-run     # print only, no writes
  python3 person_baseline.py --commit      # write baselines + alerts
"""
import os
import sqlite3
import json
import argparse
import statistics
from datetime import datetime, timedelta

import own_usual

DB = os.path.expanduser('~/passive-health-moniter/vigil.db')

MIN_DAYS_FOR_BASELINE = 7     # need this many days of history before trusting a baseline
LOOKBACK_DAYS         = 30    # how far back to pull history from
QUIET_DAYS            = 7     # the same person is not flagged again within this many days

# OWN_USUAL_V1: smallest spread to believe, smallest one-day difference that matters. Walking speed was tried on real homes
# (docs/OWN_USUAL.md); the other three are first guesses.
METRICS = [
    ("avg_speed",     "Walking Speed",   "m/s", False, 0.03, 0.10),  # (col, label, unit, only higher is worse, floor, least)
    ("avg_cadence",   "Cadence",         "spm", False, 3, 10),
    ("avg_posture",   "Posture Score",   "/100", False, 3, 10),
    ("avg_asymmetry", "Gait Asymmetry",  "%",   True, 2, 6),
]


def get_named_persons(conn):
    return conn.execute("""
        SELECT id, name, room_id FROM persons
        WHERE name IS NOT NULL AND name != ''
    """).fetchall()


def get_person_history(conn, person_id, days=own_usual.HISTORY):
    """The finished days, oldest first. OWN_USUAL_V1: not today, which at 3 am is a few hours old; and by the clock of the home,
    because detected_at is UTC and an evening in California is already the next day there."""
    cutoff = (datetime.now() - timedelta(days=days)).strftime("%Y-%m-%d")
    return conn.execute("""
        SELECT date(detected_at, 'localtime') as date,
               AVG(NULLIF(gait_speed_ms, 0))   as avg_speed,
               AVG(NULLIF(cadence_spm, 0))     as avg_cadence,
               AVG(posture_score)              as avg_posture,
               AVG(asymmetry_pct)              as avg_asymmetry,
               COUNT(*) as samples
        FROM person_detections
        WHERE person_id = ? AND date(detected_at, 'localtime') >= ? AND date(detected_at, 'localtime') < ?
        GROUP BY date(detected_at, 'localtime')
        ORDER BY date ASC
    """, (person_id, cutoff, datetime.now().strftime("%Y-%m-%d"))).fetchall()


def ensure_baseline_table(conn):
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
    conn.commit()


def compute_and_store(conn, commit: bool, explain: bool):
    ensure_baseline_table(conn)
    persons = get_named_persons(conn)
    if not persons:
        print("[INFO] No named persons yet — nothing to baseline.")
        return

    calendar = [(datetime.now() - timedelta(days=n)).strftime("%Y-%m-%d") for n in range(own_usual.HISTORY, 0, -1)]

    for p in persons:
        pid, name, room_id = p["id"], p["name"], p["room_id"]
        rows = get_person_history(conn, pid)
        days_with_data = len(rows)

        if days_with_data < MIN_DAYS_FOR_BASELINE:
            print(f"[{name:20s}] {days_with_data}/{MIN_DAYS_FOR_BASELINE} days — "
                  f"building baseline, not enough history yet.")
            continue

        by_day = {r["date"]: r for r in rows}

        for col, label, unit, higher_is_worse, floor, least in METRICS:
            vals = [by_day[d][col] for d in calendar[-LOOKBACK_DAYS:] if d in by_day and by_day[d][col] is not None]
            if len(vals) < MIN_DAYS_FOR_BASELINE:
                continue
            mean_v = statistics.mean(vals)
            std_v  = statistics.pstdev(vals) if len(vals) > 1 else 0.0

            if commit:
                conn.execute("""
                    INSERT INTO person_baselines (person_id, metric, mean_val, std_val, days_used, computed_at)
                    VALUES (?,?,?,?,?,datetime('now'))
                    ON CONFLICT(person_id, metric) DO UPDATE SET
                        mean_val=excluded.mean_val, std_val=excluded.std_val,
                        days_used=excluded.days_used, computed_at=excluded.computed_at
                """, (pid, col, mean_v, std_v, len(vals)))

            if explain:
                print(f"[{name:20s}] {label:16s} baseline mean={mean_v:.2f} std={std_v:.2f} "
                      f"({len(vals)} days)")

            # Is yesterday, or the last week, different from the days before it?
            found = own_usual.judge([by_day[d][col] if d in by_day else None for d in calendar], floor, least)
            if found and (found["off"] > 0 or not higher_is_worse):
                when = "over the last week" if found["kind"] == "change" else "yesterday"
                print(f"  [ANOMALY] {name}: {label} {when} ({found['value']:.2f} {unit}) is {abs(found['off']):.1f} spreads "
                      f"{'above' if found['off'] > 0 else 'below'} {name}'s own usual ({found['usual']:.2f} {unit}).")
                if commit:
                    existing = conn.execute("""
                        SELECT id FROM person_alerts
                        WHERE alert_type='health_signal' AND room_id=?
                        AND person_ids=? AND created_at > datetime('now', ?)
                    """, (room_id, json.dumps([pid]), f"-{QUIET_DAYS} days")).fetchone()
                    if not existing:
                        conn.execute("""
                            INSERT INTO person_alerts (alert_type, room_id, person_ids, resolved, created_at)
                            VALUES ('health_signal', ?, ?, 0, datetime('now'))
                        """, (room_id, json.dumps([pid])))

    if commit:
        conn.commit()
        print("\n[OK] Baselines and alerts committed.")
    else:
        print("\n[DRY RUN] No changes written. Run with --commit to save.")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--commit", action="store_true")
    ap.add_argument("--explain", action="store_true", help="print per-metric baseline detail")
    args = ap.parse_args()

    conn = sqlite3.connect(DB)
    conn.row_factory = sqlite3.Row
    compute_and_store(conn, commit=args.commit, explain=args.explain)
    conn.close()
