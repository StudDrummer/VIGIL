"""
LINE_UP_V1: lets a camera and a ceiling radar in the same room agree on where somebody is, without tape on the floor.

While exactly one person is in the room, the camera gives the spot of their feet in the picture and the radar gives meters in the
room. A few minutes of walking about gives hundreds of such pairs. A flat floor seen by a camera obeys one fixed 3 x 3 formula, so
the pairs are enough to find it. The two clocks are not the same (the camera's picture is read in the cloud), so the delay is
found at the same time.

It answers None until the fit is good on pairs it was not fitted to. Only Python's standard library is used.
"""
import bisect
import math
import random
import statistics

NEAR_M = 0.5                # a pair fits when it lands this close
GOOD_M, GOOD_SHARE = 0.45, 0.6   # the middle error on unseen pairs, and the share of pairs that fit
MIN_PAIRS = 150            # after calm(): three to five minutes of one person in view
MIN_SPREAD_M = 1.0          # the person has to have walked about, in both directions
DELAYS = [d / 2 for d in range(-4, 13)]     # seconds the camera's report may be early or late
TRIES = 80


def solve(a, b):
    """Plain elimination. None when there is no single answer."""
    n = len(b)
    m = [row[:] + [b[i]] for i, row in enumerate(a)]
    for c in range(n):
        top = max(range(c, n), key=lambda r: abs(m[r][c]))
        if abs(m[top][c]) < 1e-12:
            return None
        m[c], m[top] = m[top], m[c]
        for r in range(c + 1, n):
            f = m[r][c] / m[c][c]
            if f:
                for k in range(c, n + 1):
                    m[r][k] -= f * m[c][k]
    out = [0.0] * n
    for r in range(n - 1, -1, -1):
        out[r] = (m[r][n] - sum(m[r][k] * out[k] for k in range(r + 1, n))) / m[r][r]
    return out


def formula(pairs, before=None):
    """Least squares for the eight numbers that turn a spot in the picture (u, v) into (x, y) on the floor. Needs four pairs.
    `before`: an earlier answer. With it, each pair counts by its error in meters on the floor, and far-off pairs count less."""
    a, b = [[0.0] * 8 for _ in range(8)], [0.0] * 8
    for (u, v), (x, y) in pairs:
        k = 1.0
        if before:
            miss, w = off(before, ((u, v), (x, y))), before[6] * (u - 0.5) + before[7] * (v - 1) + 1
            if miss > 2 * NEAR_M or w <= 0.05:
                continue
            k = min(1.0, 0.2 / max(miss, 1e-6)) / (w * w)
        u, v = u - 0.5, v - 1                          # counted from the bottom middle of the picture: always floor, never horizon
        for row, want in (([u, v, 1, 0, 0, 0, -u * x, -v * x], x), ([0, 0, 0, u, v, 1, -u * y, -v * y], y)):
            for i in range(8):
                if row[i]:
                    b[i] += k * row[i] * want
                    for j in range(8):
                        a[i][j] += k * row[i] * row[j]
    return solve(a, b)


def place(h, u, v):
    """Where on the floor is this spot in the picture? None at or beyond the horizon."""
    u, v = u - 0.5, v - 1
    w = h[6] * u + h[7] * v + 1
    return ((h[0] * u + h[1] * v + h[2]) / w, (h[3] * u + h[4] * v + h[5]) / w) if w > 1e-3 else None


def off(h, pair):
    p = place(h, *pair[0])
    return math.dist(p, pair[1]) if p else 99.0


def robust(pairs, rnd, tries=TRIES):
    """Some pairs are simply wrong (feet behind a table, a reflection). Fit on four at a time, keep what most pairs agree with."""
    best, found = None, -1
    some = pairs if len(pairs) <= 150 else rnd.sample(pairs, 150)
    for _ in range(tries):
        h = formula(rnd.sample(pairs, 4))
        if h:
            n = sum(off(h, p) < NEAR_M for p in some)
            if n > found:
                best, found = h, n
    for _ in range(8):
        better = best and formula(pairs, best)
        if not better:
            break
        best = better
    return best


def spread(points):
    """The smaller of the two widths of a cloud of points: near zero when somebody only walked along one line."""
    mx, my = (statistics.fmean(p[i] for p in points) for i in (0, 1))
    xx, yy = statistics.fmean((p[0] - mx) ** 2 for p in points), statistics.fmean((p[1] - my) ** 2 for p in points)
    xy = statistics.fmean((p[0] - mx) * (p[1] - my) for p in points)
    small = (xx + yy) / 2 - math.sqrt(((xx - yy) / 2) ** 2 + xy ** 2)
    return 4 * math.sqrt(max(0.0, small))              # about the width that holds nearly all of them


def match(camera, radar, delay, gap=0.3):
    """Pairs of (spot in the picture, meters) for the same moment. camera: [(t, u, v)], radar: [(t, x, y)], both in time order."""
    times, out = [r[0] for r in radar], []
    for t, u, v in camera:
        t -= delay
        i = bisect.bisect_left(times, t)
        if 0 < i < len(radar):
            a, b = radar[i - 1], radar[i]
            if b[0] - a[0] <= 2 * gap:
                f = (t - a[0]) / (b[0] - a[0]) if b[0] > a[0] else 0.0
                out.append(((u, v), (a[1] + f * (b[1] - a[1]), a[2] + f * (b[2] - a[2]))))
    return out


def calm(pairs, n=5):
    """Middles of a few neighbours in time: less jitter, and a single wild pair disappears."""
    return [tuple(tuple(statistics.median(p[i][j] for p in pairs[k:k + n]) for j in (0, 1)) for i in (0, 1)) for k in range(0, len(pairs) - n + 1, n)]


def where(fit, u, v):
    """Meters in the room for a spot in the picture, or None outside the part of the room the fit was made on."""
    p = place(fit["h"], u, v)
    return p if p and fit["box"][0] <= p[0] <= fit["box"][2] and fit["box"][1] <= p[1] <= fit["box"][3] else None


def line_up(camera, radar, seed=1):
    """Returns ({"h", "box", "delay", "error", "fits", "pairs"} or None, why)."""
    rnd = random.Random(seed)
    best = None
    for delay in DELAYS:
        pairs = calm(match(camera, radar, delay))
        if len(pairs) < MIN_PAIRS:
            continue
        few = pairs if len(pairs) <= 300 else rnd.sample(pairs, 300)
        h = robust(few, rnd, 40)
        if h:
            fits = sum(min(off(h, p), 1.0) for p in few) / len(few)
            if best is None or fits < best[0]:
                best = (fits, delay)
    if best is None:
        return None, "not enough seen yet"
    pairs = calm(match(camera, radar, best[1]))
    if spread([p[1] for p in pairs]) < MIN_SPREAD_M:
        return None, "they have not walked about enough"
    # judged on stretches of time it did not see: neighbours in time are nearly the same pair
    n = max(1, len(pairs) // 10)
    blocks = [pairs[i:i + n] for i in range(0, len(pairs), n)]
    fit, test = [p for i, b in enumerate(blocks) if i % 2 == 0 for p in b], [p for i, b in enumerate(blocks) if i % 2 for p in b]
    h = robust(fit, rnd)
    if not h:
        return None, "no formula fits"
    misses = sorted(off(h, p) for p in test)
    error, fits = statistics.median(misses), sum(m < 2 * NEAR_M for m in misses) / len(misses)
    if error > GOOD_M or fits < GOOD_SHARE:
        return None, "the two do not agree yet (%.1f m apart)" % error
    xs, ys = (sorted(p[1][i] for p in pairs) for i in (0, 1))
    k = len(pairs) // 50                               # where somebody really walked; the formula is a guess beyond it
    box = [xs[k] - 0.3, ys[k] - 0.3, xs[-1 - k] + 0.3, ys[-1 - k] + 0.3]
    return {"h": robust(pairs, rnd), "box": box, "delay": best[1], "error": round(error, 2), "fits": round(fits, 2), "pairs": len(pairs)}, "ok"
