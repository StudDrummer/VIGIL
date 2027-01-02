"""
BREATH_V1: breaths per minute from a radar that gives its raw signal (Infineon BGT60TR13C), or a reason why not.

A chest moves a few millimeters with each breath, and the phase of a 60 GHz echo turns once for every 2.5 mm. That part is easy.
The hard part is saying "no reading" when somebody turns over, two people lie together, or nobody is there, because a wrong
number in a person's own baseline is worse than a missing one. So every reading has to pass all checks below.

It never gives a heart rate. In a 2026 study with a 60 GHz radar only 19 in 100 windows came within 5 beats (arXiv 2610.03570).
Two people at the same distance cannot be noticed reliably: in simulation it then gave one of the two rates 80 times in 100. Use it
only while the radar follows exactly one person in the bed.
The HLK-LD6004 gives positions only, so this file is no use with it. Only Python's standard library is used.
"""
import cmath
import math
import statistics

WAVE_MM = 299792.458 / 60000        # 60 GHz: 5.0 mm
WINDOW_S = 40                       # one reading looks at this much
LOW, HIGH = 6, 32                   # breaths a minute it will report
STILL_MM = 6.0                      # the chest moved further than this within half a second: not lying still
DEEP_MM = 0.25                      # swings smaller than this are noise
CLEAR = 0.55                        # how alike the signal is one breath later (1 = the same)
STEADY = 3.0                        # the two halves of the window may differ by this many breaths a minute
OTHER = 0.5                         # a second, unrelated rhythm this strong: two people, or a fan


def centre(iq):
    """Walls and furniture add a fixed echo. The person's echo draws an arc around it; this finds the middle of that arc."""
    n = len(iq)
    mx, my = statistics.fmean(z.real for z in iq), statistics.fmean(z.imag for z in iq)
    suu = svv = suv = suz = svz = 0.0
    for z in iq:
        u, v = z.real - mx, z.imag - my
        q = u * u + v * v
        suu, svv, suv, suz, svz = suu + u * u, svv + v * v, suv + u * v, suz + u * q, svz + v * q
    d = 2 * (suu * svv - suv * suv)
    if abs(d) < 1e-9 * max(1e-30, (suu + svv) ** 2) or n < 10:
        return complex(0, 0)
    return complex(mx + (suz * svv - svz * suv) / d, my + (svz * suu - suz * suv) / d)


def chest(iq):
    """Millimeters the chest moved, from the complex echo at the person's distance."""
    mid, angle, last, out = centre(iq), 0.0, None, []
    for z in iq:
        a = cmath.phase(z - mid)
        if last is not None:
            angle += (a - last + math.pi) % (2 * math.pi) - math.pi        # the shorter way round
        last = a
        out.append(angle * WAVE_MM / (4 * math.pi))
    return out


def _smooth(x, n):
    out, total, half = [], 0.0, n // 2
    add = [0.0]
    for v in x:
        total += v
        add.append(total)
    for i in range(len(x)):
        a, b = max(0, i - half), min(len(x), i + half + 1)
        out.append((add[b] - add[a]) / (b - a))
    return out


def _alike(x, lag):
    a, b = x[:-lag], x[lag:]
    top = sum(p * q for p, q in zip(a, b))
    return top / math.sqrt(max(1e-12, sum(p * p for p in a) * sum(q * q for q in b)))


def _power(x, hz, per_min):
    w = 2 * math.pi * per_min / 60 / hz
    z = sum(v * cmath.exp(-1j * w * i) * (0.5 - 0.5 * math.cos(2 * math.pi * i / (len(x) - 1))) for i, v in enumerate(x))
    return abs(z) ** 2


def rate(mm, hz):
    """(breaths a minute, None) or (None, the reason). mm: how the chest moved, hz: readings a second (10 or more)."""
    if hz < 10 or len(mm) < WINDOW_S * hz * 0.9:
        return None, "not enough signal"
    if any(not math.isfinite(v) for v in mm):
        return None, "broken signal"
    fast = _smooth(mm, max(1, int(hz * 0.15)))
    step = max(1, int(hz / 2))
    if max(abs(b - a) for a, b in zip(fast, fast[step:])) > STILL_MM:
        return None, "moving"
    every = max(1, int(hz // 10))                       # ten readings a second are plenty from here on
    hz = hz / every
    x = _smooth(mm, every * 2 + 1)[::every]
    slow = _smooth(x, int(hz * 60 / LOW) | 1)
    x = _smooth([a - b for a, b in zip(x, slow)], max(1, int(hz * 0.5)) | 1)
    x = x[int(hz * 2):-int(hz * 2)]
    if 2.83 * statistics.pstdev(x) < DEEP_MM:
        return None, "nobody breathing in view"
    first, last = int(hz * 60 / HIGH), min(int(hz * 60 / LOW) + 1, len(x) - 20)
    a = {lag: _alike(x, lag) for lag in range(first - 1, last + 2)}
    peaks = [lag for lag in range(first, last + 1) if a[lag] >= a[lag - 1] and a[lag] > a[lag + 1] and a[lag] >= CLEAR]
    if not peaks:
        return None, "no clear rhythm"
    best = max(a[p] for p in peaks)
    lag = min(p for p in peaks if a[p] >= best - 0.15)  # two breaths later looks alike too: take the first
    bend = a[lag - 1] - 2 * a[lag] + a[lag + 1]
    per_min = 60 * hz / (lag + (0.5 * (a[lag - 1] - a[lag + 1]) / bend if bend else 0.0))
    grid = [LOW + 0.5 * i for i in range(int((HIGH - LOW) * 2) + 1)]
    p = [_power(x, hz, g) for g in grid]
    top = max(p)
    near = [q for g, q in zip(grid, p) if abs(g - per_min) > 3.5]
    if near and max(near) > OTHER * top:
        return None, "two rhythms at once"
    half = len(x) // 2
    parts = []
    for part in (x[:half], x[half:]):
        q = [_power(part, hz, g) for g in grid]
        parts.append(grid[q.index(max(q))])
    if abs(parts[0] - parts[1]) > STEADY or min(abs(per_min - v) for v in parts) > STEADY:
        return None, "not steady"
    return round(per_min, 1), None


def night(readings):
    """One number for a night from many windows: {"rate", "readings", "share"}, or None when too little of the night was clear."""
    good = [r for r, _ in readings if r is not None]
    if len(good) < 30 or len(good) < 0.1 * len(readings):
        return None
    return {"rate": round(statistics.median(good), 1), "readings": len(good), "share": round(len(good) / len(readings), 2)}
