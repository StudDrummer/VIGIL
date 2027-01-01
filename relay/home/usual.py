"""
USUAL_V1: each person against their own usual, when several sensors in several rooms each saw part of their day.

A camera and a radar do not measure the same pace for the same walk, and a new sensor must never look like a change in somebody's
health. So every sensor is compared with its own past days first, and only then are they put together:
  - averages (pace, breaths): how far is each sensor from ITS usual, then the middle of that;
  - counts (toilet visits, hours in bed): added up over the same sensors on every day compared, never over different ones.
Today is never part of its own usual. A day with holes, or with too much "someone" in it, is not compared.

AWAY_V1: neither is a day somebody was mostly out. A real home (CASAS "milan") was empty for eleven days: without this rule those days were
"different", were then learned as usual, and the ordinary weeks after them were "different" again. Such a day is said out loud
("mostly not seen at home"), because somebody who is not seen all day may also need a call.

"Unusual for one day" works as in ROOM_RADAR_V1. "Different" looks at a whole week, not three days: with seven numbers a person,
three days agreeing by chance gave nearly four wrong notices a month in simulation, a week about one (sim_usual.py).
How strict both are was set on 14 real homes (real_homes.py, "build" half): stricter for one odd day and less strict for a whole week
found more changes with fewer notices than the first guess (3.5 and 1.8).
"""
import os
import statistics
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "radar"))
import room_radar as rr  # noqa: E402

NUMBERS = dict(rr.NUMBERS, breaths=("Breaths a minute at night", "", 0.4, 2.0))
AVERAGES = ("pace", "breaths")
WEEK, WEEK_SEEN = 7, 5      # a lasting change: the last 7 days, at least 5 of them seen, and all but one on the same side
UNUSUAL = 4.5               # one day this many usual spreads away
CHANGE = 1.3                # ... and their middle this many usual spreads away
YOUNG = 4                   # a spread learned from few days is too small by luck: widen it by 1 + 4 / days
NAMED_MIN = 0.8             # share of the time in that room that could be given a name
AWAY = 0.5                  # seen at home for less than this share of the usual time: a day out, not a day to compare

def away(days):
    """For every day: False, or (hours seen at home, usual hours) when they were mostly out. False when no sensor says how long."""
    out, known = [], []
    for i, d in enumerate(days):
        srcs = frozenset(s for s, p in d["sources"].items() if p.get("present_h") is not None)
        parts = [d["sources"][s] for s in srcs]
        if not parts or any(p.get("covered", 0) < rr.COVERED_MIN or p.get("named", 1.0) < NAMED_MIN for p in parts):
            out.append(False)
            continue
        hours, base = sum(p["present_h"] for p in parts), [h for j, s, h in known if i - j <= rr.LOOKBACK and s == srcs]      # a radar taken away is not a trip
        usually = statistics.median(base) if len(base) >= 3 else None
        out.append((hours, usually) if usually is not None and hours < AWAY * usually else False)
        if not out[-1]:
            known.append((i, srcs, hours))
    return out


def good(part, key):
    return part is not None and part.get(key) is not None and part.get("covered", 0) >= rr.COVERED_MIN and part.get("named", 1.0) >= NAMED_MIN


def series(days, key, n):
    """Every day as one comparable number, built only from what the first n days say is usual. None when sensors are missing.
    days: [{"sources": {"bath radar": {"covered": 0.98, "named": 0.95, "toilet_visits": 6}}}], oldest first."""
    past, out_of_home = {}, [False] * len(days) if key in AVERAGES else away(days)
    for d in [d for d, a in zip(days[:n], out_of_home) if not a][-rr.LOOKBACK:]:
        for src, part in d["sources"].items():
            if good(part, key):
                past.setdefault(src, []).append(part[key])
    mids = {src: statistics.median(v) for src, v in past.items() if len(v) >= rr.MIN_DAYS}
    mids = {src: m for src, m in mids.items() if m > 0 or key not in AVERAGES and any(past[src])}
    out = []
    if key in AVERAGES:
        scale = mids[max(mids, key=lambda s: (len(past[s]), s))] if mids else None
        for d in days:
            off = [d["sources"][src][key] / m for src, m in mids.items() if good(d["sources"].get(src), key)]
            out.append({key: scale * statistics.fmean(off) if off else None})
    else:
        for d, a in zip(days, out_of_home):
            whole = not a and bool(mids) and all(good(d["sources"].get(src), key) for src in mids)
            out.append({key: sum(d["sources"][src][key] for src in mids) if whole else None})
    return out


def usual(history, key):
    """(middle, spread) of the past days, or None while still learning."""
    vals = [d[key] for d in history[-rr.LOOKBACK:] if d[key] is not None]
    if len(vals) < rr.MIN_DAYS:
        return None
    mid = statistics.median(vals)
    spread = 1.4826 * statistics.median(abs(v - mid) for v in vals) * (1 + YOUNG / len(vals))
    return mid, max(spread, NUMBERS[key][2])


def unusual(history, day, key):
    u = usual(history, key)
    return bool(u) and day[key] is not None and abs(day[key] - u[0]) >= max(UNUSUAL * u[1], NUMBERS[key][3])


def changed(days, key):
    """(the week's middle, the usual middle) when the last week differs from the days before it, else None."""
    u, week = usual(days[:-WEEK], key), [d[key] for d in days[-WEEK:] if d[key] is not None]
    if u is None or len(week) < WEEK_SEEN:
        return None
    off, need = statistics.median(week) - u[0], max(CHANGE * u[1], NUMBERS[key][3] / 2)
    side = 1 if off > 0 else -1
    agree = sum((v - u[0]) * side >= need / 2 for v in week)
    return (statistics.median(week), u[0]) if abs(off) >= need and agree >= len(week) - 1 else None


def compare(days):
    """One line per number for the last day, in plain words. States: learning, unknown, usual, unusual, change, away."""
    days = days[-3 * rr.LOOKBACK:]                     # nothing older is used, and the box is slow
    out, gone = [], away(days)[-1]
    if gone:
        out.append(line("home", "away", "Mostly not seen at home today: %.1f h, usually %.0f" % gone))
    for key, (words, unit, _, _) in NUMBERS.items():
        seen = [sum(good(p, key) for p in (d["sources"].get(s) for d in days[:-1][-rr.LOOKBACK:])) for s in {s for d in days for s in d["sources"]}]
        if not any(seen) and not any(good(p, key) for p in days[-1]["sources"].values()):
            continue                                   # no sensor in this home measures it: say nothing about it
        one, week = series(days, key, len(days) - 1), series(days, key, max(0, len(days) - WEEK))
        u = usual(one[:-1], key)
        if u is None:
            out.append(line(key, "learning", "%s: still learning, %d of %d days" % (words, min(max(seen, default=0), rr.MIN_DAYS), rr.MIN_DAYS)))
        elif one[-1][key] is None:
            out.append(line(key, "unknown", "%s: not enough seen today" % words))
        else:
            change = changed(week, key)
            state = "change" if change else "unusual" if unusual(one[:-1], one[-1], key) else "usual"
            day, base = change or (one[-1][key], u[0])
            text = "%s: %s, usually %g" % (words, ("%g %s" % (round(day, 2), unit)).strip(), round(base, 2))
            text += {"change": ". Different from usual for a week", "unusual": ". Unusual for one day", "usual": ""}[state]
            out.append(line(key, state, text))
    return out


def line(key, state, text):
    return {"key": key, "state": state, "text": text}
