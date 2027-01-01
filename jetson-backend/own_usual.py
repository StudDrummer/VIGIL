"""
OWN_USUAL_V1: is this finished day, or this last week, different from somebody's own usual?

Used by person_baseline.py (each person) and Server.py (activity at home). It replaces "1.5 standard deviations from the average", which
an ordinary day passes about one time in eight for every number watched. The same comparing as relay/home/usual.py, kept small here
because the camera server has no other use for that file.
  - the day judged is a finished one and is never part of its own usual;
  - usual is the median of the 30 days before, and the spread is the median distance from it, so one odd day does not move either;
  - one day has to be far outside usual ("unusual"); a small difference only counts when a whole week agrees ("change").
"""
import statistics

MIN_DAYS, LOOKBACK = 7, 30
WEEK, WEEK_SEEN = 7, 5      # a lasting change: 5 of the last 7 days seen, and all but one on the same side
UNUSUAL = 4.5               # one day this many spreads away
CHANGE = 1.3                # ... or the middle of the week this many spreads away
YOUNG = 4                   # a spread learned from few days is too small by luck: widen it by 1 + 4 / days
HISTORY = LOOKBACK + WEEK   # finished days judge() can use


def usual(vals, floor):
    """(middle, spread) of the days before, or None while still learning."""
    vals = [v for v in vals[-LOOKBACK:] if v is not None]
    if len(vals) < MIN_DAYS:
        return None
    mid = statistics.median(vals)
    return mid, max(1.4826 * statistics.median(abs(v - mid) for v in vals) * (1 + YOUNG / len(vals)), floor)


def judge(vals, floor, least):
    """vals: one value a calendar day, oldest first, None for a day without one; the last is the day judged.
    floor: the smallest spread to believe. least: the smallest difference on one day that matters (half of it for a whole week).
    None, or {"kind": "change" | "unusual", "value", "usual", "off": spreads away, with its sign}."""
    if not vals or vals[-1] is None:
        return None
    week, before = [v for v in vals[-WEEK:] if v is not None], usual(vals[:-WEEK], floor)
    if before and len(week) >= WEEK_SEEN:
        mid, spread = before
        off, need = statistics.median(week) - mid, max(CHANGE * spread, least / 2)
        side = 1 if off > 0 else -1
        if abs(off) >= need and sum((v - mid) * side >= need / 2 for v in week) >= len(week) - 1:
            return {"kind": "change", "value": statistics.median(week), "usual": mid, "off": off / spread}
    before = usual(vals[:-1], floor)
    if before and abs(vals[-1] - before[0]) >= max(UNUSUAL * before[1], least):
        return {"kind": "unusual", "value": vals[-1], "usual": before[0], "off": (vals[-1] - before[0]) / before[1]}
    return None
