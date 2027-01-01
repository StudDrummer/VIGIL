#!/usr/bin/env python3
"""RADAR_CHARTS_V1: turns the saved tests into charts.html, chart-*.svg, summary.json and roommap.txt.
Made by "vigil_radar.py report" and after every test. Python's standard library only, nothing to install.

ROOM_MAP_V1, fixed on 2026-12-25, before the sensor had arrived and before any data existed:
  low(t)   = how many points the radar sees below half a meter, averaged over 3 seconds
  raw      = the highest low(t) in a trial
  room     = the highest (low(t) - mean) / spread, with mean and spread from the empty room in the SAME water state
             (spread never counted as less than 1 point)
  line     = just above the highest everyday movement of the DRY test (so no false alarm there)
  question = with that line kept, what happens in the test with the shower running, raw against room?
One bathroom and few trials: this shows whether the idea is worth testing properly, nothing more."""
import html
import json
import os

import vigil_radar as vr

INK, SOFT, GRID = "#1b1f1d", "#5d6863", "#d9dfdc"
DRY, WET, ALARM = "#1769c2", "#0b8f86", "#c62f2b"
BANDS = ("#7a1f1b", "#d9822b", "#e9c46a", "#a9c7de")          # floor to head: the floor band is the dark one
BAND_NAMES = ("0 to 0.5 m", "0.5 to 1 m", "1 to 1.5 m", "1.5 to 2 m")
WINDOW = 6                                                     # samples: 3 seconds


# ------------------------------------------------------------------ data
def series(folder):
    """{(trial, attempt): [samples]} of one session."""
    out = {}
    for r in vr.read_lines(os.path.join(folder, "series.jsonl")):
        if r.get("n") is not None:
            out.setdefault((r["n"], r.get("try")), []).append(r)
    return out


def load(sim):
    base = vr.results_dir(sim)
    ss = vr.sessions(sim)
    for s in ss:
        got = series(os.path.join(base, s["folder"]))
        s["good"] = [dict(t, series=got.get((t["n"], t["at"]), [])) for t in s["trials"] if t.get("ok")]
    return ss


def low(rows):
    """Points below half a meter, averaged over 3 s. Moments without height bands are left out."""
    x = [r["heights"][0] * r["heights"][1] / 100.0 for r in rows if r.get("heights")]
    return [sum(x[i:i + WINDOW]) / WINDOW for i in range(len(x) - WINDOW + 1)]


def baseline(session):
    x = [v for t in session["good"] if t["kind"] == "empty" for v in low(t["series"])]
    if len(x) < 60:                                            # half a minute at least
        return None
    m = sum(x) / len(x)
    return m, max(1.0, (sum((v - m) ** 2 for v in x) / len(x)) ** 0.5)


def scores(session, room):
    out = {"move": [], "drop": []}
    b = baseline(session) if room else (0.0, 1.0)
    if b is None:
        return None
    for t in session["good"]:
        if t["kind"] in out:
            x = low(t["series"])
            if x:
                out[t["kind"]].append((max(x) - b[0]) / b[1])
    return out


def room_map(ss):
    """One result per bathroom and radar height that has both a finished dry and a finished wet test."""
    out = []
    keys = sorted({(s["place"], s["settings_wanted"]["height_cm"]) for s in ss})
    for place, h in keys:
        pick = {w: [s for s in ss if (s["place"], s["settings_wanted"]["height_cm"], s["water"]) == (place, h, w) and s.get("done")]
                for w in ("off", "on")}
        if not pick["off"] or not pick["on"]:
            continue
        dry, wet = pick["off"][-1], pick["on"][-1]
        res = {"place": place, "height_cm": h}
        for name, room in (("raw", False), ("room", True)):
            a, b = scores(dry, room), scores(wet, room)
            if not a or not b or min(len(a["move"]), len(b["move"]), len(b["drop"])) < 5:
                res = None
                break
            line = max(a["move"])
            res[name] = {"line": round(line, 2),
                         "dry_drops": [sum(v > line for v in a["drop"]), len(a["drop"])],
                         "wet_drops": [sum(v > line for v in b["drop"]), len(b["drop"])],
                         "wet_false": [sum(v > line for v in b["move"]), len(b["move"])]}
        if res:
            out.append(res)
    return out


def room_text(maps, sim):
    if not maps:
        return ("Room map: not enough data yet. It needs a finished test with the water off and one with it on, in the same "
                "bathroom at the same height, and a radar that gives height bands.")
    out = ["SIMULATED. NOT REAL DATA." if sim else "Room map: does learning the empty room help when the shower runs?"]
    for m in maps:
        out += ["", "%s, radar at %d cm. The line was set on the dry test and not moved." % (m["place"], m["height_cm"])]
        for name, label in (("raw", "Without the room map"), ("room", "With the room map   ")):
            d, f = m[name]["wet_drops"], m[name]["wet_false"]
            out.append("  %s  shower on: %d of %d dummy drops found, %d of %d everyday movements a false alarm" % (label, d[0], d[1], f[0], f[1]))
    out += ["", "The rule was written down on 2026-12-25, before any data. One bathroom, few trials: a first look, not a result to generalize."]
    return "\n".join(out)


# ------------------------------------------------------------------ CONFIRM_TEST_V1 and ROOM_STATES_V1 (rules in vigil_radar.py)
def low_share(rows):
    """LOW_SHARE_V1, exactly as written down after the pilot: seconds until one height report with 10 or more points, 85% or more
    of them below half a meter. None if there is none."""
    return next((r["s"] for r in rows if r.get("heights") and r["heights"][0] >= 10 and r["heights"][1] >= 85), None)


def faded(rows):
    """After the person is on the floor (as LOW_SHARE_V1 sees it): seconds until a report with fewer than 10 points."""
    down = low_share(rows)
    return None if down is None else next((r["s"] for r in rows if r["s"] > down and r.get("heights") and r["heights"][0] < 10), None)


def confirm(session):
    """Counts for one session: {kind: {n, radar, low, either, unseen}}. unseen: trials without any height report."""
    out = {}
    for t in session["good"]:
        if t["kind"] == "empty":
            continue
        d = out.setdefault(t["kind"], {"n": 0, "radar": 0, "low": 0, "either": 0, "unseen": 0, "faded": []})
        radar, low_ = bool(t["alarms"]), low_share(t["series"]) is not None
        d["n"] += 1
        d["radar"] += radar
        d["low"] += low_
        d["either"] += radar or low_
        d["unseen"] += not any(r.get("heights") for r in t["series"])
        if t["kind"] == "mat":
            d["faded"].append(faded(t["series"]))
    return out


def new_tests_text(ss, sim):
    out = []
    for s in ss:
        kind = s.get("design")
        if not kind:
            continue
        out += ["", "%s, water %s, radar at %d cm%s" % (s["place"], s["water"], s["settings_wanted"]["height_cm"], "" if s.get("done") else "   NOT FINISHED")]
        if kind == "confirm":
            c = confirm(s)
            for k, label in (("mat", "Falls by a person, found"), ("move", "Look-alikes, false alarm"), ("lie", "Lying down on purpose, alarm")):
                if k in c:
                    d = c[k]
                    out.append("  " + label)
                    for which, name in (("radar", "the radar's own alarm"), ("low", "LOW_SHARE_V1 (tested unchanged)"), ("either", "either one")):
                        out.append("    %-33s %s" % (name, vr.share(d[which], d["n"], vr.wilson(d[which], d["n"]))))
                    if d["unseen"]:
                        out.append("    no height report came in %d of them (LOW_SHARE_V1 cannot find those)" % d["unseen"])
            f = c.get("mat", {}).get("faded", [])
            gone = sorted(x for x in f if x is not None)
            if f:
                out.append("  Lying still after a fall: under 10 points left within 30 s in %d of %d%s" % (
                    len(gone), len(f), ", first at %.0f to %.0f s" % (gone[0], gone[-1]) if gone else ""))
        else:
            for t in s["good"]:
                h = [r["heights"][0] for r in t["series"] if r.get("heights")]
                m = [r["move"] for r in t["series"] if r.get("move") is not None]
                if t["kind"] == "empty":
                    out.append("  Empty, %-26s person seen %3.0f%% of the time, movement %3.0f of 100, points %3.0f (most %d), %d alarm%s" % (
                        t["what"], 100 * t["person_seen"], sum(m) / len(m) if m else 0, sum(h) / len(h) if h else 0, max(h or [0]),
                        t["alarms"], "" if t["alarms"] == 1 else "s"))
            mv = [t for t in s["good"] if t["kind"] == "move"]
            if mv:
                k = sum(1 for t in mv if t["alarms"])
                out.append("  Ordinary movements, false alarm   " + vr.share(k, len(mv), vr.wilson(k, len(mv))))
    if not out:
        return ""
    return "\n".join(["SIMULATED. NOT REAL DATA." if sim else "The new tests, by the rules written down on 2026-12-28 before them"] + out + [
        "", "One room and one person: a first look. The pilot's 8 falls suggested LOW_SHARE_V1, so they are not added here."])


# ------------------------------------------------------------------ drawing
def esc(s):
    return html.escape(str(s), quote=True)


def text(x, y, s, size=13, color=INK, anchor="start", weight="400"):
    return '<text x="%.1f" y="%.1f" font-size="%d" fill="%s" text-anchor="%s" font-weight="%s">%s</text>' % (x, y, size, color, anchor, weight, esc(s))


def line(x1, y1, x2, y2, color=GRID, w=1.0, dash=""):
    return '<line x1="%.1f" y1="%.1f" x2="%.1f" y2="%.1f" stroke="%s" stroke-width="%.1f"%s/>' % (
        x1, y1, x2, y2, color, w, ' stroke-dasharray="%s"' % dash if dash else "")


def svg(w, h, parts, label):
    return ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 %d %d" width="%d" height="%d" role="img" aria-label="%s" '
            'font-family="Helvetica, Arial, sans-serif"><rect width="%d" height="%d" fill="#ffffff"/>%s</svg>' % (w, h, w, h, esc(label), w, h, "".join(parts)))


def chart_rates(rows, sim):
    """Every share as a dot with its 95% range."""
    lines = []
    for r in rows:
        where = "%s, shower %s" % (r["place"], r["water"])
        c = WET if r["water"] == "on" else DRY
        for label, k, n, rng in (("dummy drops found", r["drops_detected"], r["drops"], r["drop_range"]),
                                 ("falls by a person, found", r["mats_detected"], r["mats"], r["mat_range"]),
                                 ("movements, false alarm", r["moves_false"], r["moves"], r["move_range"])):
            if n:
                lines.append((where, label, k, n, rng, ALARM if "false" in label else c))
    if not lines:
        return None
    w, left, right, top = 760, 300, 640, 62
    x = lambda v: left + (right - left) * v
    heads = [i for i in range(len(lines)) if not i or lines[i][0] != lines[i - 1][0]]
    at = lambda i: top + 36 + 30 * i + 34 * (sum(1 for q in heads if q <= i) - 1)
    h = at(len(lines) - 1) + 58
    p = [text(16, 26, "What the radar's own fall alarm did" + (" (SIMULATED)" if sim else ""), 16, weight="700"),
         text(16, 44, "Dot: share of trials. Bar: where the true rate probably lies (95%).", 12, SOFT)]
    for v in (0, .25, .5, .75, 1):
        p += [line(x(v), top - 6, x(v), h - 36), text(x(v), h - 20, "%d%%" % (100 * v), 12, SOFT, "middle")]
    for i, (where, label, k, n, rng, c) in enumerate(lines):
        y = at(i)
        if i in heads:
            if i:
                p.append(line(16, y - 42, 744, y - 42))
            p.append(text(16, y - 21, where, 13, INK, weight="700"))
        p += [text(left - 14, y + 4, label, 13, INK, "end"),
              line(x(rng[0]), y, x(rng[1]), y, c, 3), '<circle cx="%.1f" cy="%.1f" r="6" fill="%s"/>' % (x(k / n), y, c),
              text(right + 16, y + 4, "%d of %d" % (k, n), 13, weight="700")]
    return svg(w, h, p, "Share of trials with an alarm, with 95 percent ranges")


def chart_drops(ss, sim, most=24):
    """Each drop as its height bands over time: a fall is the color sinking to the floor band."""
    ts = [(s, t) for s in ss for t in s["good"] if t["kind"] in ("drop", "mat") and any(r.get("heights") for r in t["series"])][-most:]
    if not ts:
        return None
    cols, cw, ch, gx, gy, top = 3, 232, 92, 16, 46, 92
    rows = (len(ts) + cols - 1) // cols
    p = [text(16, 26, "Where the radar saw movement during each fall" + (" (SIMULATED)" if sim else ""), 16, weight="700"),
         text(16, 44, "Share of points at each height, over the first 30 seconds. Black line: the radar's fall alarm.", 12, SOFT)]
    for i, (c, n) in enumerate(zip(BANDS, BAND_NAMES)):
        p += ['<rect x="%d" y="56" width="12" height="12" fill="%s"/>' % (16 + 110 * i, c), text(33 + 110 * i, 66, n, 12, SOFT)]
    for i, (s, t) in enumerate(ts):
        x0, y0 = 16 + (i % cols) * (cw + gx), top + (i // cols) * (ch + gy)
        p += [text(x0, y0 + 2, "%s, shower %s, %s %d" % (s["place"][:16], s["water"], "mat fall" if t["kind"] == "mat" else "drop", t["n"]), 11, SOFT),
              '<rect x="%.1f" y="%.1f" width="%d" height="%d" fill="#f4f6f5"/>' % (x0, y0 + 8, cw, ch)]
        for r in t["series"]:
            if not r.get("heights") or r["s"] > 30 or not r["heights"][0]:
                continue
            y, tot = y0 + 8 + ch, float(sum(r["heights"][1:])) or 1.0
            for band, c in zip(r["heights"][1:], BANDS):
                hh = ch * band / tot
                y -= hh
                p.append('<rect x="%.1f" y="%.1f" width="%.1f" height="%.1f" fill="%s"/>' % (x0 + cw * r["s"] / 30.0, y, cw / 60.0 + .3, hh, c))
        if t["first_alarm_s"] is not None and t["first_alarm_s"] <= 30:
            xa = x0 + cw * t["first_alarm_s"] / 30.0
            p += [line(xa, y0 + 6, xa, y0 + 8 + ch, "#ffffff", 5), line(xa, y0 + 4, xa, y0 + 8 + ch, "#000000", 2.2)]
        p.append(text(x0 + cw, y0 + ch + 22, "found after %.1f s" % t["first_alarm_s"] if t["alarms"] else "MISSED", 11, INK if t["alarms"] else ALARM, "end", "700"))
        p.append(text(x0, y0 + ch + 22, "0 to 30 s", 11, SOFT))
    return svg(760, top + rows * (ch + gy) + 4, p, "Height bands over time for each fall")


def chart_empty(ss, sim):
    """What an empty bathroom looks like to the radar, quiet against shower running."""
    ts = [(s, t) for s in ss for t in s["good"] if t["kind"] == "empty" and t["series"]][-6:]
    if not ts:
        return None
    p = [text(16, 26, "The empty room, as the radar sees it" + (" (SIMULATED)" if sim else ""), 16, weight="700"),
         text(16, 44, "Movement from 0 to 100, with nobody in the room. Higher means the room itself looks alive.", 12, SOFT)]
    y0, h = 74, 74
    for i, (s, t) in enumerate(ts):
        y, x0, w = y0 + i * (h + 34), 16, 640
        rows = [r for r in t["series"] if r.get("move") is not None]
        end = max([r["s"] for r in rows] + [1.0])
        pts = " ".join("%.1f,%.1f" % (x0 + w * r["s"] / end, y + h - h * min(100, r["move"]) / 100.0) for r in rows)
        avg = sum(r["move"] for r in rows) / len(rows) if rows else 0
        c = WET if s["water"] == "on" else DRY
        p += [text(x0, y - 6, "%s, shower %s, %.0f min" % (s["place"], s["water"], end / 60), 12, SOFT),
              '<rect x="%d" y="%.1f" width="%d" height="%d" fill="#f4f6f5"/>' % (x0, y, w, h),
              '<polyline points="%s" fill="none" stroke="%s" stroke-width="1.6"/>' % (pts, c),
              text(x0 + w + 12, y + h / 2.0, "average %.0f" % avg, 13, weight="700"),
              text(x0 + w + 12, y + h / 2.0 + 18, "%d alarm%s" % (t["alarms"], "" if t["alarms"] == 1 else "s"), 12, ALARM if t["alarms"] else SOFT)]
    return svg(760, y0 + len(ts) * (h + 34), p, "Movement reading in the empty room over time")


def write(sim):
    base = vr.results_dir(sim)
    ss, rows = load(sim), vr.summarize(sim)
    if not rows:
        return
    maps = room_map(ss)
    with open(os.path.join(base, "roommap.txt"), "w") as f:
        f.write(room_text(maps, sim) + "\n")
    vr.save_json(os.path.join(base, "summary.json"), {"simulated": bool(sim), "made": vr.stamp(), "rows": rows, "room_map": maps,
                                                      "height_bands": any(r.get("heights") for s in ss for t in s["good"] for r in t["series"])})
    new = new_tests_text(ss, sim)
    if new:
        with open(os.path.join(base, "newtests.txt"), "w") as f:
            f.write(new + "\n")
    figs = [("rates", chart_rates(rows, sim)), ("drops", chart_drops(ss, sim)), ("empty", chart_empty(ss, sim))]
    for name, x in figs:
        if x:
            with open(os.path.join(base, "chart-%s.svg" % name), "w") as f:
                f.write(x)
    page = ('<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width"><title>Bathroom radar results</title>'
            '<style>body{font-family:Helvetica,Arial,sans-serif;margin:24px auto;max-width:800px;color:%s;background:#fff}svg{max-width:100%%;height:auto;margin:12px 0}'
            'pre{white-space:pre-wrap;font-size:14px;line-height:1.5}</style><h1>Bathroom radar results</h1>%s%s<h2>The numbers</h2><pre>%s</pre>%s<h2>Room map</h2><pre>%s</pre></html>' % (
                INK, "<p><strong>SIMULATED: a rehearsal with a pretend sensor. Not real data.</strong></p>" if sim else "",
                "".join(x for _n, x in figs if x), esc(vr.report_text(sim).strip()),
                "<h2>The new tests</h2><pre>%s</pre>" % esc(new) if new else "", esc(room_text(maps, sim))))
    with open(os.path.join(base, "charts.html"), "w") as f:
        f.write(page)
