"""OWN_USUAL_V1: an ordinary day is not news, a real change is, and it is said once."""
import json
import os
import random
import sys
import tempfile
import time
from datetime import datetime, timedelta

home = tempfile.mkdtemp()
os.environ["HOME"] = home
os.environ["TZ"] = "America/Los_Angeles"; time.tzset()          # the server writes UTC, a day is the home's own day
os.makedirs(os.path.join(home, "passive-health-moniter"))
os.environ.setdefault("VIGIL_API_KEY", "test-key")
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "jetson-backend"))
import person_baseline as P  # noqa: E402
import Server  # noqa: E402

Server.init_db()
sms = []
Server.send_sms = lambda m, *a, **k: sms.append(m)
TODAY = datetime.now().replace(hour=3, minute=0, second=0, microsecond=0)      # the night job runs at 3


C = Server.get_db()


def fresh():
    c = C
    c.rollback()
    for t in ("persons", "person_detections", "person_alerts", "person_baselines", "daily_summary", "alerts"):
        c.execute("DELETE FROM %s" % t)
    c.execute("UPDATE config SET watch_owner_pid=NULL WHERE id=1")
    c.execute("INSERT INTO persons (id, name, is_resident, room_id) VALUES ('p1','Ana',1,'room_1')")
    sms.clear()
    return c


def seen(c, days_ago, hour, speed, cadence=95, posture=80, asym=5):
    at = (TODAY - timedelta(days=days_ago)).replace(hour=hour)
    c.execute("INSERT INTO person_detections (person_id, room_id, detected_at, gait_speed_ms, cadence_spm, posture_score, asymmetry_pct) "
              "VALUES ('p1','room_1',?,?,?,?,?)", (time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(at.timestamp())), speed, cadence, posture, asym))


def walks(c, speed_on, first=40):
    rng = random.Random(3)
    for ago in range(first, 0, -1):
        for hour in (9, 13, 20):                  # 20:00 in California is already tomorrow in UTC
            seen(c, ago, hour, speed_on(ago) + rng.gauss(0, 0.02))


def notices(c):
    P.compute_and_store(c, commit=True, explain=False)
    return c.execute("SELECT COUNT(*) FROM person_alerts WHERE alert_type='health_signal'").fetchone()[0]


def test_a_night_walk_to_the_bathroom_is_not_a_day():
    c = fresh(); walks(c, lambda ago: 0.85)
    seen(c, 0, 1, 0.60)                           # 1 am today, half asleep: today has hardly begun
    assert notices(c) == 0
    mean, days = c.execute("SELECT mean_val, days_used FROM person_baselines WHERE metric='avg_speed'").fetchone()
    assert abs(mean - 0.85) < 0.01 and days == 30, (mean, days)


def test_a_slower_week_is_noticed_once_and_late_evening_belongs_to_its_own_day():
    c = fresh(); walks(c, lambda ago: 0.72 if ago <= 7 else 0.85)
    assert notices(c) == 1
    assert notices(c) == 1                        # the job runs again: nothing new
    c = fresh(); walks(c, lambda ago: 0.72 if ago == 1 else 0.85)
    assert notices(c) == 0                        # one slower day is an ordinary thing


def test_one_very_different_day_is_noticed():
    c = fresh(); walks(c, lambda ago: 0.45 if ago == 1 else 0.85)
    assert notices(c) == 1


def summary(c, ago, active, still=20.0, rhr=None):
    c.execute("INSERT OR REPLACE INTO daily_summary (date, active_minutes, activity_level_pct, longest_stillness_min, resting_hr) VALUES (?,?,?,?,?)",
              ((TODAY - timedelta(days=ago)).strftime("%Y-%m-%d"), active, 40, still, rhr))


def texts(c, ago=0):
    n = len(sms)
    Server._check_anomalies(c, (TODAY - timedelta(days=ago)).strftime("%Y-%m-%d"))
    return sms[n:]


def test_an_ordinary_quieter_day_at_home_sends_no_text():
    c = fresh()
    for ago in range(40, 1, -1):
        summary(c, ago, 120 + 15 * (-1) ** ago)
    summary(c, 1, 92)                             # a quarter less than usual, 1.9 standard deviations
    assert texts(c) == []


def test_a_quieter_week_at_home_is_told_once_even_if_the_first_days_were_never_checked():
    for synced_from in (12, 3):                   # the check only runs when a phone syncs
        c = fresh()
        for ago in range(40, 0, -1):
            summary(c, ago, (100 if ago <= 14 else 130) + 8 * (ago % 3 - 1))
        told = [t for ago in range(synced_from, -1, -1) for t in texts(c, ago)]
        assert len(told) == 1 and "week" in told[0] and "usually 130" in told[0], told
        a = json.loads(c.execute("SELECT payload FROM alerts").fetchone()[0])
        assert a["who"] == "Everyone at home" and a["metric"] == "Activity Level" and "baseline" not in a, a


def test_hours_without_moving_are_told_the_next_day():
    c = fresh()
    for ago in range(40, 0, -1):
        summary(c, ago, 120, still=300 if ago == 1 else 25 + ago % 5)
    told = texts(c)
    assert len(told) == 1 and "300" in told[0], told
    assert texts(c) == []


def test_more_activity_than_usual_is_not_a_warning():
    c = fresh()
    for ago in range(40, 0, -1):
        summary(c, ago, 300 if ago <= 7 else 120)
    assert texts(c) == []


if __name__ == "__main__":
    bad = 0
    for name, t in sorted(globals().items()):
        if name.startswith("test_"):
            try:
                t(); print("ok  ", name)
            except AssertionError as e:
                bad += 1; print("FAIL", name, str(e)[:150])
    sys.exit(bad)
