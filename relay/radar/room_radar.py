#!/usr/bin/env python3
"""
ROOM_RADAR_V1: one ceiling radar per room, for homes that do not want a camera (docs/CEILING_RADAR.md).
The sensor is a Hi-Link HLK-LD6004 (60 GHz). It reports up to three people as positions, never a picture.

    python3 room_radar.py demo                                  a pretend room, no sensor needed
    python3 room_radar.py room --size 4x3.5 --at 2,1.75 --mount 244      describe the real room, once
    python3 room_radar.py zone bed 0,0,2,1.5                    where the bed, toilet, chair and door are
    python3 room_radar.py check                                 is the sensor wired and answering?
    python3 room_radar.py axes                                  stand where it asks: which way up and round does it see the room?
    python3 room_radar.py watch                                 who it sees and where, live
    python3 room_radar.py run                                   record the room, day after day
    python3 room_radar.py report                                today against this room's own usual days, and a map

NOTHING HERE ALERTS ANYONE. A "possible fall" is written down so it can be compared with what really happened.
Only Python's standard library is used. Positions stay on this machine.

What it will not do: say WHO somebody is. It knows how many people there are and follows each one. Walking pace and the
other personal numbers are kept only while exactly one person is in the room, and the report says how much time that was.

Wire format (facts checked against Hi-Link's manual, ESPHome and the MIT-licensed HLK_LD6004 Arduino library):
    01 | id (2) | length (2) | type (2) | check | data, little-endian | check         check = NOT (xor of the bytes before)
NOT yet confirmed on a real LD6004: which of its axes points down when it hangs on a ceiling ("axes" finds out), and how
good its heights are. Every limit below is a first guess, to be tested against staged falls before anything depends on it.
"""
import argparse
import datetime
import glob
import html
import json
import math
import os
import random
import statistics
import struct
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from vigil_radar import Port, RadarError, append, read_lines, save_json, say  # noqa: E402

# ---------------------------------------------------------------- the sensor's messages
SOF, MAX_DATA = 0x01, 1024
T_CONTROL, T_TARGETS, T_INSTALL, T_VERSION = 0x0201, 0x0A04, 0x0A11, 0xFFFF
C_TARGETS_ON, C_INSTALL_TOP, C_INSTALL_ASK = 0x08, 0x13, 0x15
GAP_S = 0.3                                            # the C1001 forgot settings sent back to back; be slow here too


def check_byte(data):
    x = 0
    for b in data:
        x ^= b
    return ~x & 0xFF


def frame(kind, data=b"", number=0x8000):
    head = struct.pack(">BHHH", SOF, number, len(data), kind)
    out = head + bytes([check_byte(head)])
    return out + data + bytes([check_byte(data)]) if data else out


def control(command, number=0x8000):
    return frame(T_CONTROL, struct.pack("<I", command), number)


class Parser:
    """Bytes in, (type, data) out. A damaged message is counted and skipped without losing the next one."""
    def __init__(self):
        self.buf, self.bad = b"", 0

    def feed(self, data):
        self.buf += data
        out = []
        while True:
            i = self.buf.find(bytes([SOF]))
            if i < 0:
                self.buf = b""
                return out
            self.buf = self.buf[i:]
            if len(self.buf) < 8:
                return out
            n, kind = struct.unpack(">HH", self.buf[3:7])
            if check_byte(self.buf[:7]) != self.buf[7] or n > MAX_DATA:
                self.buf = self.buf[1:]                # a 01 inside something else: not a start
                continue
            size = 8 + (n + 1 if n else 0)
            if len(self.buf) < size:
                return out
            body = self.buf[8:8 + n]
            if n and check_byte(body) != self.buf[8 + n]:
                self.bad += 1
                self.buf = self.buf[1:]
                continue
            out.append((kind, body))
            self.buf = self.buf[size:]


def targets(body):
    """[(id, x, y, z)] in meters, or None when the message does not add up."""
    if len(body) < 4:
        return None
    n = struct.unpack_from("<I", body)[0]
    if len(body) != 4 + 20 * n:
        return None
    out = []
    for i in range(n):
        x, y, z, _, who = struct.unpack_from("<fffii", body, 4 + 20 * i)
        if all(math.isfinite(v) and abs(v) < 20 for v in (x, y, z)):
            out.append((who, x, y, z))
    return out


# ---------------------------------------------------------------- the room
ROOM = {"name": "room", "size": [4.0, 4.0], "radar": [2.0, 2.0], "mount": 2.44, "down": None, "turn": 0, "mirror": False, "zones": []}
KINDS = ("bed", "toilet", "chair", "door", "other")


class Room:
    def __init__(self, conf):
        self.__dict__.update(dict(ROOM, **conf))
        self.zones = [dict(z) for z in self.zones]

    def place(self, x, y, z):
        """The sensor's x, y, z as (across, along, height above the floor) in this room."""
        flat, depth = (z, y) if self.down == "y" else (y, z)
        flat = -flat if self.mirror else flat
        a = math.radians(self.turn)
        return (self.radar[0] + x * math.cos(a) - flat * math.sin(a),
                self.radar[1] + x * math.sin(a) + flat * math.cos(a), self.mount - abs(depth))

    def inside(self, x, y, slack=0.4):
        return -slack <= x <= self.size[0] + slack and -slack <= y <= self.size[1] + slack

    def zone(self, x, y, kind=None, slack=0.0):
        for z in self.zones:
            x0, y0, x1, y1 = z["box"]
            if (kind is None or z["kind"] == kind) and x0 - slack <= x <= x1 + slack and y0 - slack <= y <= y1 + slack:
                return z
        return None

    def has_door(self):
        return any(z["kind"] == "door" for z in self.zones)


# ---------------------------------------------------------------- following people
CONFIRM_HITS, CONFIRM_S = 5, 1.0       # seen 5 times within a second, or it is a reflection
SMOOTH_S = 0.35
MOST = 0.3                             # one dot never moves a person further than this share of the way: a single reflection, just as
                                       # somebody on the floor fades from view, must not stand them up again
GONE_S = 2.0                           # not seen for this long: left, or sitting too still to be seen
HOLD_S = 30 * 60                       # how long a still person stays "here, last seen at ..." when they were not at the door
HOLD_NO_DOOR_S = 60                    # the same when nobody has said where the door is
DOOR_M = 0.6


class Track:
    def __init__(self, n, who, x, y, h, t):
        self.n, self.who, self.x, self.y, self.h = n, who, x, y, h
        self.born, self.seen, self.hits, self.ok, self.held = t, t, 1, False, False
        self.start = self.dot = (x, y)                 # start: the middle of the first dots, because one dot can be far off
        self.trail, self.beside = [(t, x, y)], 0

    def walking(self):
        """Were they on the move when last seen?"""
        old = self.trail[0]
        return math.hypot(self.x - old[1], self.y - old[2]) >= MOVING_MS * max(0.5, self.seen - old[0])


class Tracker:
    """Joins the sensor's dots into people. Two things radars get wrong are handled on purpose:
    a person who sits still fades from view (they are kept, marked "held", not counted as gone), and someone appearing in
    the middle of a room is a held person moving again, because people come in through doors."""
    def __init__(self, room):
        self.room, self.tracks, self.next = room, [], 1

    def people(self):
        return [k for k in self.tracks if k.ok]

    def update(self, t, dots):
        """dots: [(id, x, y, height)] in room meters. Returns [("enter"|"leave"|"lost", track)]."""
        events, free = [], [d for d in dots if self.room.inside(d[1], d[2])]
        pairs = []
        for k in self.tracks:
            if k.held:
                continue
            reach = min(1.5, 0.6 + 2.0 * (t - k.seen))
            for d in free:
                # from the last dot too: the smoothed place trails half a meter behind somebody who walks briskly
                away = min(math.hypot(d[1] - k.x, d[2] - k.y), math.hypot(d[1] - k.dot[0], d[2] - k.dot[1]))
                if away <= reach:
                    pairs.append((away - (0.3 if d[0] == k.who else 0) + 0.5 * abs(d[3] - k.h), id(d), k, d))
        used_k, used_d = set(), set()
        for _, _, k, d in sorted(pairs, key=lambda p: p[:2]):
            if id(k) in used_k or id(d) in used_d:
                continue
            used_k.add(id(k))
            used_d.add(id(d))
            a = min(MOST, 1 - math.exp(-max(0.0, t - k.seen) / SMOOTH_S))
            k.x, k.y, k.h = k.x + a * (d[1] - k.x), k.y + a * (d[2] - k.y), k.h + a * (d[3] - k.h)
            k.who, k.seen, k.hits, k.dot = d[0], t, k.hits + 1, d[1:3]
            if k.hits <= CONFIRM_HITS:
                k.start = tuple(s + (v - s) / k.hits for s, v in zip(k.start, d[1:3]))
            k.trail = [p for p in k.trail if t - p[0] <= 1.5] + [(t, k.x, k.y)]
        for d in free:
            if id(d) not in used_d:
                self.tracks.append(Track(0, d[0], d[1], d[2], d[3], t))
        for k in self.tracks:
            if not k.ok and k.seen == t:
                k.beside += any(o.ok and o.seen == t and math.hypot(o.x - k.x, o.y - k.y) <= 1.5 for o in self.tracks)
        for k in list(self.tracks):
            if not k.ok:
                if k.hits >= CONFIRM_HITS:
                    back = self._back(k)
                    if back:
                        back.x, back.y, back.h, back.who, back.seen, back.held = k.x, k.y, k.h, k.who, t, False
                        self.tracks.remove(k)
                    else:
                        k.ok, k.n, self.next = True, self.next, self.next + 1
                        events.append(("enter", k))
                elif t - k.born > CONFIRM_S:
                    self.tracks.remove(k)
            elif not k.held and t - k.seen > GONE_S:
                # lying in the doorway is not leaving, and neither is sitting still a step away from it
                if k.h >= LOW_M and (self.room.zone(k.x, k.y, "door") or self.room.zone(k.x, k.y, "door", DOOR_M) and k.walking()):
                    self.tracks.remove(k)
                    events.append(("leave", k))
                else:
                    k.held = True
            elif k.held and t - k.seen > (HOLD_S if self.room.has_door() else HOLD_NO_DOOR_S):
                self.tracks.remove(k)
                events.append(("lost", k))
        return events

    def _back(self, new):
        """Is this new person one of those already here? Three cases, and where they are and how high decides between them:
        a person whose dots jump (somebody new right beside them, never seen in the same moment as them); a held person who moves
        again; and, when the door is known, anyone who appears away from it, because people come in through doors."""
        def unlike(k):
            return math.hypot(k.x - new.start[0], k.y - new.start[1]) + abs(k.h - new.h)
        at_door = self.room.zone(new.start[0], new.start[1], "door", DOOR_M)
        found, held = [], []
        for k in self.tracks:
            away = math.hypot(k.x - new.start[0], k.y - new.start[1])
            lower = k.h < LOW_M and new.h >= LOW_M + 0.2
            if k.ok and not k.held and new.beside < 2 and away <= 1.5 and abs(k.h - new.h) <= 0.5:
                found.append(k)
            elif k.ok and k.held and not (at_door and lower):      # a helper coming in is not the fallen person getting up
                held.append(k)
                if away <= (0.5 if at_door else 1.0):
                    found.append(k)
        if not found and self.room.has_door() and not at_door:
            found = held
        return min(found, key=unlike) if found else None


# ---------------------------------------------------------------- what happened in the room
MOVING_MS = 0.25                       # slower than this is "still"
WALK_M, WALK_STRAIGHT = 1.5, 0.85      # a walk worth timing: 1.5 m in a fairly straight line
LOW_M, UP_M = 0.55, 0.9                # body centre near the floor / upright
LOW_S, SLOW_LOW_S = 20, 90             # low after being upright a moment ago / low however it happened
DROP_S = 6
LOW_SEEN_S = 1.5                       # ... and really seen low for this long
RISE_S = 1.0                           # half way up counts only after this long: one stray reading as they fade is not getting up
STILL_S = 30 * 60                      # not moving for this long, away from the bed and the chair
VISIT_S = 10
OUT_OF_BED_S = 10


class Life:
    """Turns followed people into events: in and out, visits to the bed or toilet, walks and their pace, long stillness,
    a possible fall. Kept for one person at a time where the number is personal."""
    def __init__(self, room, out):
        self.room, self.out, self.mem, self.t = room, out, {}, None
        self.totals = {}

    def emit(self, t, what, **more):
        self.out(dict({"t": round(t, 1), "what": what}, **more))

    def add(self, key, s):
        self.totals[key] = self.totals.get(key, 0.0) + s

    def update(self, t, tracker, events):
        dt = 0.0 if self.t is None else min(2.0, max(0.0, t - self.t))
        self.t = t
        people = tracker.people()
        alone = len(people) == 1
        for what, k in events:
            if what != "enter":
                self._close(t, k.n)
            self.emit(t, what, person=k.n, people=len(people))
        self.add("covered", dt)
        if people:
            self.add("present", dt)
            if alone:
                self.add("alone", dt)
        for k in people:
            came_in = bool(self.room.zone(k.start[0], k.start[1], "door", DOOR_M))       # people come through doors upright
            m = self.mem.setdefault(k.n, {"path": [], "walk": None, "zone": None, "up_at": k.born if came_in else None, "low_at": None, "told_low": False,
                                          "rise": None, "still_at": t, "still_xy": (k.x, k.y), "told_still": False, "alone": alone})
            self._person(t, dt, k, m, alone)

    def _person(self, t, dt, k, m, alone):
        if not k.held and k.seen == t:
            m["path"] = [p for p in m["path"] if t - p[0] <= 1.0] + [(t, k.x, k.y)]
        p = m["path"]
        speed = 0.0
        if not k.held and len(p) > 1 and p[-1][0] - p[0][0] >= 0.4:
            speed = math.hypot(p[-1][1] - p[0][1], p[-1][2] - p[0][2]) / (p[-1][0] - p[0][0])
        moving = speed >= MOVING_MS
        if alone:
            self.add("active" if moving else "still", dt)
        # sitting up and shuffling to the edge of the bed is not walking
        self._walk(t, k, m, moving and not any(z["kind"] in ("bed", "chair") for z in [self.room.zone(k.x, k.y)] if z), alone)
        zone = self._visit(t, k, m, alone)
        # a possible fall: low outside the bed. Someone who fades from view while low still counts: that is what a fall looks like.
        in_bed = self.room.zone(k.x, k.y, "bed", 0.2)
        m["rise"] = None if k.h < LOW_M else k.seen if m["rise"] is None else m["rise"]
        still_low = k.h < LOW_M or m["low_at"] is not None and k.seen - m["rise"] < RISE_S
        if k.h >= UP_M:
            m["up_at"], m["low_at"], m["told_low"] = t, None, False
        elif still_low and not in_bed:
            if m["low_at"] is None:
                m["low_at"] = t
                m["fast"] = m["up_at"] is not None and t - m["up_at"] <= DROP_S
            if not m["told_low"] and t - m["low_at"] >= (LOW_S if m["fast"] else SLOW_LOW_S):
                m["told_low"] = True
                self.emit(t, "possible_fall", person=k.n, x=round(k.x, 2), y=round(k.y, 2), quick=m["fast"], faded=k.held,
                          alone=alone, at=zone["name"] if zone else None)
        else:
            m["low_at"] = None
        if k.held and m["low_at"] is not None and (m["rise"] or k.seen) - m["low_at"] < LOW_SEEN_S:
            m["low_at"] = None                         # one low reading just before they faded is a wobble, not a fall
        if math.hypot(k.x - m["still_xy"][0], k.y - m["still_xy"][1]) > 0.5:
            m["still_at"], m["still_xy"], m["told_still"] = t, (k.x, k.y), False
        resting = zone and zone["kind"] in ("bed", "chair")
        if not resting and not m["told_still"] and t - m["still_at"] >= STILL_S:
            m["told_still"] = True
            self.emit(t, "long_still", person=k.n, minutes=round((t - m["still_at"]) / 60), at=zone["name"] if zone else None)

    def _walk(self, t, k, m, moving, alone):
        if moving:
            m["walk"] = m["walk"] or {"pts": [], "alone": True}
            m["walk"]["pts"].append((t, k.x, k.y))
            m["walk"]["alone"] &= alone
            m["walk"]["last"] = t
        elif m["walk"] and t - m["walk"]["last"] > 0.6:
            self._walked(m["walk"], k.n)
            m["walk"] = None

    def _walked(self, w, n):
        pts = w["pts"]
        net = math.hypot(pts[-1][1] - pts[0][1], pts[-1][2] - pts[0][2])
        every = pts[::3] + [pts[-1]]
        length = sum(math.hypot(b[1] - a[1], b[2] - a[2]) for a, b in zip(every, every[1:]))
        if net < WALK_M or net / max(length, 0.01) < WALK_STRAIGHT:
            return
        # pace over the middle of the walk: starting and stopping would make every short walk look slow
        mid = [p for p in pts if 0.2 * net <= math.hypot(p[1] - pts[0][1], p[2] - pts[0][2]) <= 0.8 * net]
        if len(mid) < 3 or mid[-1][0] <= mid[0][0]:
            return
        pace = math.hypot(mid[-1][1] - mid[0][1], mid[-1][2] - mid[0][2]) / (mid[-1][0] - mid[0][0])
        self.emit(pts[-1][0], "walk", person=n, meters=round(net, 2), pace=round(pace, 3), alone=w["alone"])

    def _visit(self, t, k, m, alone):
        v = m["zone"]
        now = self.room.zone(k.x, k.y)
        if v and (now is None or now["name"] != v["name"]):
            still_there = self.room.zone(k.x, k.y, v["kind"], 0.25)
            if still_there and still_there["name"] == v["name"]:
                v["away"] = None                       # on the edge: not a new visit
                return self._named(v["name"])
            v["away"] = v["away"] or t
            if t - v["away"] < (OUT_OF_BED_S if v["kind"] == "bed" else 2):
                return now
            self._end_visit(v, v["away"], k.n)
            v = m["zone"] = None
        if now and not v:
            m["zone"] = {"name": now["name"], "kind": now["kind"], "from": t, "away": None, "alone": alone}
        elif v:
            v["away"] = None
            v["alone"] &= alone
        return now

    def _named(self, name):
        return next((z for z in self.room.zones if z["name"] == name), None)

    def _end_visit(self, v, t, person):
        if t - v["from"] >= VISIT_S and v["kind"] != "door":
            self.emit(t, "visit", person=person, zone=v["name"], kind=v["kind"], seconds=round(t - v["from"]), alone=v["alone"])

    def _close(self, t, n):
        m = self.mem.pop(n, None)
        if m and m["walk"]:
            self._walked(m["walk"], n)                 # walked straight out of the door
        if m and m["zone"]:
            self._end_visit(m["zone"], m["zone"]["away"] or t, n)

    def finish(self):
        for n in list(self.mem):
            self._close(self.t, n)


# ---------------------------------------------------------------- a day, and this room's own usual days
NIGHT = (22, 6)
MIN_DAYS, LOOKBACK = 7, 30             # the same patience as the camera's person_baseline.py
UNUSUAL = 3.5                          # one day is unusual when it is this many usual spreads away
TREND, TREND_DAYS = 2.0, 3             # a change: this many days in a row on the same side, their middle one this many spreads away
COVERED_MIN = 0.8                      # a day with holes in it is not compared
# name -> (words, unit, smallest spread and smallest change worth a sentence)
NUMBERS = {"pace": ("Walking pace", "m/s", 0.03, 0.10), "active_min": ("Time moving", "min", 8, 30),
           "walks": ("Walks across the room", "", 3, 8), "bed_h": ("Time in bed", "h", 0.3, 1.0),
           "night_bed_exits": ("Times up at night", "", 0.7, 2), "toilet_visits": ("Toilet visits", "", 0.8, 3)}


def day_numbers(events, totals, length_s=86400):
    """One day's numbers. None where there was not enough to say anything."""
    walks = [e for e in events if e["what"] == "walk" and e["alone"]]
    bed = [e for e in events if e["what"] == "visit" and e["kind"] == "bed" and e["alone"]]

    def night(e):
        h = datetime.datetime.fromtimestamp(e["t"]).hour
        return h >= NIGHT[0] or h < NIGHT[1]
    covered = totals.get("covered", 0) / length_s
    present = totals.get("present", 0)
    out = {"covered": round(min(1, covered), 3), "alone_share": round(totals.get("alone", 0) / present, 2) if present else None,
           "pace": round(statistics.median(w["pace"] for w in walks), 3) if len(walks) >= 5 else None,
           "active_min": round(totals.get("active", 0) / 60, 1), "walks": len(walks),
           "bed_h": round(sum(e["seconds"] for e in bed) / 3600, 2),
           "night_bed_exits": sum(1 for e in bed if night(e)),
           "toilet_visits": sum(1 for e in events if e["what"] == "visit" and e["kind"] == "toilet" and e["alone"]),
           "possible_falls": sum(1 for e in events if e["what"] == "possible_fall")}
    return out


def usual(history, key):
    """(middle, spread, days) of this room's own past days, or None while it is still learning."""
    vals = [d[key] for d in history[-LOOKBACK:] if d.get(key) is not None and d.get("covered", 0) >= COVERED_MIN]
    if len(vals) < MIN_DAYS:
        return None
    mid = statistics.median(vals)
    spread = 1.4826 * statistics.median(abs(v - mid) for v in vals)
    return mid, max(spread, NUMBERS[key][2]), len(vals)


def unusual(history, day, key):
    """-1, 0 or +1: is this day below, like or above the days BEFORE it? Today is never part of its own usual."""
    u = usual(history, key)
    if u is None or day.get(key) is None or day.get("covered", 0) < COVERED_MIN:
        return 0
    off = day[key] - u[0]
    return (off > 0) - (off < 0) if abs(off) >= max(UNUSUAL * u[1], NUMBERS[key][3]) else 0


def changed(days, key):
    """Have the last days all moved the same way? Judged against the days before them, so a change cannot hide in its own usual.
    Smaller than one unusual day, because three days agreeing says more than one."""
    last, u = days[-TREND_DAYS:], usual(days[:-TREND_DAYS], key)
    if u is None or any(d.get(key) is None or d.get("covered", 0) < COVERED_MIN for d in last):
        return False
    offs = [d[key] - u[0] for d in last]
    need = max(TREND * u[1], NUMBERS[key][3] / 2)
    return (min(offs) >= need / 2 or max(offs) <= -need / 2) and abs(statistics.median(offs)) >= need


def compare(days):
    """days: oldest first, the last one is the day asked about. One line per number, in plain words."""
    out = []
    for key, (words, unit, _, _) in NUMBERS.items():
        day, u = days[-1], usual(days[:-1], key)
        if u is None:
            have = sum(1 for d in days[:-1][-LOOKBACK:] if d.get(key) is not None and d.get("covered", 0) >= COVERED_MIN)
            out.append({"key": key, "words": words, "state": "learning", "text": "%s: still learning, %d of %d days" % (words, have, MIN_DAYS)})
            continue
        if day.get(key) is None or day.get("covered", 0) < COVERED_MIN:
            out.append({"key": key, "words": words, "state": "unknown", "text": "%s: not enough seen today" % words})
            continue
        state = "change" if changed(days, key) else "unusual" if unusual(days[:-1], day, key) else "usual"
        base = usual(days[:-TREND_DAYS], key) if state == "change" else u
        text = "%s: %g %s, usually %g" % (words, round(day[key], 2), unit, round(base[0], 2))
        text = text.replace(" ,", ",")
        if state == "change":
            text += ". Different from usual %d days in a row" % TREND_DAYS
        elif state == "unusual":
            text += ". Unusual for one day"
        out.append({"key": key, "words": words, "state": state, "text": text})
    return out


# ---------------------------------------------------------------- a picture of the room
def room_map(room, trails, falls, title, lines=(), note=""):
    """A page with the room from above: where people were, never what they looked like."""
    S, P = 120, 30
    w, h = room.size[0] * S, room.size[1] * S
    o = ["<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 %d %d' role='img' aria-label='The room from above'>" % (w + 2 * P, h + 2 * P),
         "<rect x='%d' y='%d' width='%d' height='%d' rx='8' fill='#fff' stroke='#8a94a0' stroke-width='3'/>" % (P, P, w, h)]
    for z in room.zones:
        x0, y0, x1, y1 = [v * S + P for v in z["box"]]
        o.append("<rect x='%.0f' y='%.0f' width='%.0f' height='%.0f' rx='6' fill='#e8eef4' stroke='#b5c0cc'/>" % (x0, y0, x1 - x0, y1 - y0))
        o.append("<text x='%.0f' y='%.0f' font-size='15' fill='#46515c'>%s</text>" % (x0 + 8, y0 + 20, html.escape(z["name"])))
    for i, pts in enumerate(trails):
        if len(pts) > 1:
            o.append("<polyline fill='none' stroke='%s' stroke-width='3' stroke-opacity='.75' stroke-linejoin='round' points='%s'/>" % (
                ("#0b6e99", "#b3541e", "#4c7a34")[i % 3], " ".join("%.0f,%.0f" % (x * S + P, y * S + P) for x, y in pts)))
    o.append("<circle cx='%.0f' cy='%.0f' r='7' fill='#46515c'/><text x='%.0f' y='%.0f' font-size='13' fill='#46515c'>radar</text>" % (
        room.radar[0] * S + P, room.radar[1] * S + P, room.radar[0] * S + P + 11, room.radar[1] * S + P + 5))
    for x, y in falls:
        o.append("<circle cx='%.0f' cy='%.0f' r='16' fill='none' stroke='#b3261e' stroke-width='4'/>"
                 "<text x='%.0f' y='%.0f' font-size='15' fill='#b3261e'>possible fall</text>" % (x * S + P, y * S + P, x * S + P - 45, y * S + P + 36))
    o.append("</svg>")
    return ("<!doctype html><html lang='en'><meta charset='utf-8'><meta name='viewport' content='width=device-width'><title>%s</title>"
            "<style>body{font:17px/1.5 system-ui,sans-serif;max-width:720px;margin:32px auto;padding:0 16px;color:#1d252c;background:#f6f8fa}"
            "svg{width:100%%;height:auto}li{margin:4px 0}.n{color:#46515c}</style><h1>%s</h1><p class='n'>%s</p>%s<ul>%s</ul></html>") % (
        html.escape(title), html.escape(title), html.escape(note), "".join(o), "".join("<li>%s</li>" % html.escape(x) for x in lines))


# ---------------------------------------------------------------- a pretend sensor
class PretendRoom:
    """Plays a script through the real message format. script: [(seconds, {person: (x, y, height) to reach by then})].
    Dots carry the noise Hi-Link states (about 0.4 m is its typical error; here 0.12 m spread), and a person who does not
    move fades after a while, as on real radars."""
    def __init__(self, room, script, seed=1, fade_s=25, t0=0.0, noise=0.12):
        self.room, self.script, self.rnd, self.fade_s, self.noise = room, script, random.Random(seed), fade_s, noise
        self.t, self.at, self.moved, self.no = t0, {}, {}, 0

    def messages(self):
        """(time, bytes) ten times a second."""
        for seconds, goals in self.script:
            start, steps = dict(self.at), max(1, int(seconds * 10))
            for who in [w for w in start if w not in goals]:
                self.at.pop(who)
            for i in range(1, steps + 1):
                self.t += 0.1
                dots = []
                for who, goal in goals.items():
                    a = start.get(who, goal)
                    pos = tuple(a[j] + (goal[j] - a[j]) * i / steps for j in range(3))
                    if who not in self.at or math.dist(pos, self.at[who]) > 0.005:
                        self.moved[who] = self.t
                    self.at[who] = pos
                    if self.t - self.moved[who] < self.fade_s:
                        dots.append((who, pos))
                body = struct.pack("<I", len(dots))
                for who, p in dots:
                    x, y, h = [v + self.rnd.gauss(0, self.noise) for v in p]
                    flat, depth = y - self.room.radar[1], self.room.mount - h
                    y, z = (depth, flat) if self.room.down == "y" else (flat, depth)
                    body += struct.pack("<fffii", x - self.room.radar[0], y, z, 0, who)
                self.no = (self.no + 1) % 0x8000
                yield self.t, frame(T_TARGETS, body, self.no)


DEMO = {"name": "Pretend bedroom", "size": [4.6, 3.8], "radar": [2.3, 1.9], "mount": 2.44, "down": "z", "zones": [
    {"name": "Bed", "kind": "bed", "box": [0, 0, 2.0, 1.5]}, {"name": "Chair", "kind": "chair", "box": [3.7, 0, 4.6, 0.9]},
    {"name": "Door", "kind": "door", "box": [3.9, 2.9, 4.6, 3.8]}]}
DEMO_SCRIPT = [
    (60, {1: (0.9, 0.8, 0.6)}), (3, {1: (1.6, 1.3, 0.8)}), (2, {1: (1.9, 1.8, 1.1)}),                 # lying, sitting up, standing
    (3.0, {1: (4.0, 3.1, 1.1)}), (1, {1: (4.2, 3.4, 1.1)}), (15, {}),                                 # walks out of the door
    (1, {1: (4.1, 3.3, 1.1)}), (3.4, {1: (4.1, 0.6, 1.1)}), (2, {1: (4.1, 0.5, 0.75)}), (90, {1: (4.1, 0.5, 0.75)}),   # in, sits
    (1, {1: (4.1, 0.5, 0.75), 2: (4.2, 3.3, 1.1)}), (3, {1: (4.1, 0.5, 0.75), 2: (2.4, 2.4, 1.1)}),   # a visitor comes and goes
    (20, {1: (4.0, 0.6, 0.75), 2: (2.5, 2.2, 1.1)}), (3, {1: (4.1, 0.5, 0.75), 2: (4.2, 3.4, 1.1)}), (10, {1: (4.1, 0.55, 0.75)}),
    (2, {1: (3.8, 0.9, 1.1)}), (3, {1: (1.6, 2.6, 1.1)}), (0.8, {1: (1.3, 2.9, 0.2)}), (60, {1: (1.3, 2.9, 0.2)})]      # gets up, walks, falls


def play(room, stream):
    """Runs a stream of (time, bytes) through everything. Returns (events, totals, trails)."""
    events, trails, parser, tracker = [], {}, Parser(), Tracker(room)
    life = Life(room, events.append)
    for t, data in stream:
        for kind, body in parser.feed(data):
            dots = targets(body) if kind == T_TARGETS else None
            if dots is None:
                continue
            placed = [(who,) + room.place(x, y, z) for who, x, y, z in dots]
            life.update(t, tracker, tracker.update(t, placed))
            for k in tracker.people():
                if not k.held:
                    trails.setdefault(k.n, []).append((k.x, k.y))
    life.finish()
    return events, life.totals, trails


# ---------------------------------------------------------------- commands
def folder():
    d = os.environ.get("VIGIL_ROOM_DIR", os.path.join(HERE, "results", "rooms"))
    os.makedirs(d, exist_ok=True)
    return d


def load_room():
    try:
        with open(os.path.join(folder(), "room.json")) as f:
            return json.load(f)
    except OSError:
        raise RadarError("Describe the room first, for example:  python3 room_radar.py room --size 4x3.5 --at 2,1.75 --mount 244")


def numbers(text, n, sep=","):
    try:
        out = [float(v) for v in text.lower().split(sep)]
    except ValueError:
        out = []
    if len(out) != n or not all(math.isfinite(v) and v >= 0 for v in out):
        raise RadarError("%s should be %d numbers in meters, like %s" % (text, n, sep.join(["2", "1.5", "4", "3"][:n])))
    return out


def find_port(given):
    """Never the Pi's own pins without being told: the bathroom radar (C1001) uses those."""
    if given:
        return given
    found = sorted(glob.glob("/dev/serial/by-id/*") or glob.glob("/dev/ttyUSB*") + glob.glob("/dev/cu.usbserial*"))
    if len(found) == 1:
        return found[0]
    raise RadarError("No USB serial adapter found." if not found else "More than one USB serial adapter. Say which with --port:  " + "  ".join(found))


def open_radar(args):
    port = Port(find_port(args.port))
    for n, command in enumerate((C_INSTALL_TOP, C_TARGETS_ON, C_INSTALL_ASK)):
        port.write(control(command, 0x8001 + n))
        time.sleep(GAP_S)
    return port


def listen(port, seconds=None, quiet_s=15):
    """(time, type, data) as it arrives. A sensor that says nothing at all is an error, not an empty room."""
    parser, heard, start = Parser(), time.monotonic(), time.monotonic()
    while seconds is None or time.monotonic() - start < seconds:
        for kind, body in parser.feed(port.read(0.2)):
            heard = time.monotonic()
            yield time.time(), kind, body, parser.bad
        if time.monotonic() - heard > quiet_s:
            raise RadarError("The radar has said nothing for %d s. Check its 3.3 V supply (it needs 1 A) and that its TX goes to the adapter's RX." % quiet_s)


def cmd_room(args):
    size, at = numbers(args.size, 2, "x"), numbers(args.at, 2)
    if min(size) < 1 or at[0] > size[0] or at[1] > size[1]:
        raise RadarError("The radar has to be inside the room, and the room at least 1 m each way.")
    if not 180 <= args.mount <= 400:
        raise RadarError("--mount is the radar's height above the floor in centimeters, between 180 and 400.")
    path = os.path.join(folder(), "room.json")
    old = {}
    if os.path.exists(path):
        old = load_room()
    save_json(path, dict(ROOM, **dict(old, name=args.name or old.get("name", "room"), size=size, radar=at, mount=args.mount / 100, down=None)))
    say("Saved. Measure every zone from the same corner, seen from above:  python3 room_radar.py zone bed 0,0,2,1.5   Then run axes.")


def cmd_zone(args):
    conf, box = load_room(), numbers(args.box, 4)
    if box[0] >= box[2] or box[1] >= box[3] or box[2] > conf["size"][0] + 0.01 or box[3] > conf["size"][1] + 0.01:
        raise RadarError("A zone is left,top,right,bottom in meters, inside the room (%g x %g m)." % tuple(conf["size"]))
    name = (args.name or args.kind.capitalize()).strip()
    conf["zones"] = [z for z in conf["zones"] if z["name"] != name] + [{"name": name, "kind": args.kind, "box": box}]
    save_json(os.path.join(folder(), "room.json"), conf)
    say("%s saved. Zones now: %s" % (name, ", ".join(z["name"] for z in conf["zones"])))


def cmd_check(args):
    port, n, most, top, bad, other = open_radar(args), 0, 0, None, 0, set()
    try:
        for _, kind, body, bad in listen(port, args.seconds):
            if kind == T_TARGETS and targets(body) is not None:
                n, most = n + 1, max(most, len(targets(body)))
            elif kind == T_INSTALL and body:
                top = body[0] == 0
            else:
                other.add("0x%04X" % kind)
    finally:
        port.close()
    say("Position messages: %.1f a second (about 10 expected). Damaged messages: %d. Most people at once: %d." % (n / args.seconds, bad, most))
    say("Ceiling mode: %s" % {True: "on", False: "OFF. Run check again; it asks for ceiling mode every time.", None: "it did not answer"}[top])
    if other:
        say("Other message types seen: " + ", ".join(sorted(other)))
    return 0 if n and top else 1


def down_axis(samples, mount):
    """From someone standing right under it: two axes read near zero and the one that points down reads the distance to them."""
    y, z = (statistics.median(abs(s[i]) for s in samples) for i in (1, 2))
    big, small, name = (y, z, "y") if y > z else (z, y, "z")
    return name if 0.3 <= big <= mount and small < 0.5 and big - small > 0.3 else None


def fit_turn(pairs):
    """pairs: [((x, flat) the radar said, (x, y) where the person really was, from the radar)], two places or more.
    Returns (turn in degrees, mirrored?, error in meters), or None when the places cannot tell left from right."""
    found = []
    for mirror in (False, True):
        c = s = 0.0
        for (a, b), (x, y) in pairs:
            b = -b if mirror else b
            c, s = c + a * x + b * y, s + a * y - b * x
        turn = math.atan2(s, c)
        off = [math.hypot(a * math.cos(turn) - (-b if mirror else b) * math.sin(turn) - x,
                          a * math.sin(turn) + (-b if mirror else b) * math.cos(turn) - y) for (a, b), (x, y) in pairs]
        found.append((max(off), math.degrees(turn), mirror))
    found.sort()
    return (round(found[0][1], 1), found[0][2], found[0][0]) if found[1][0] - found[0][0] > 0.4 else None


def one_person(port, seconds):
    got = []
    port.read(0)                                       # what piled up while the person was walking there
    for _, kind, body, _ in listen(port, seconds):
        dots = targets(body) if kind == T_TARGETS else None
        if dots and len(dots) == 1:
            got.append(dots[0][1:])
    if len(got) < 20:
        raise RadarError("It saw exactly one person in only %d messages. Is anyone else in the room? Try again. Nothing was saved." % len(got))
    return got


def cmd_axes(args):
    conf = load_room()
    spots = [z for z in conf["zones"] if math.dist([(z["box"][0] + z["box"][2]) / 2, (z["box"][1] + z["box"][3]) / 2], conf["radar"]) > 0.8]
    if len(spots) < 2:
        raise RadarError("Add two zones first, like the bed and the door, away from the radar:  python3 room_radar.py zone door 3,3,4,3.5")
    input("Only one person in the room. Stand right under the radar, then press Enter and keep standing there.")
    port = open_radar(args)
    try:
        got = one_person(port, args.seconds)
        say("It said:  x %.2f  y %.2f  z %.2f m" % tuple(statistics.median(g[i] for g in got) for i in range(3)))
        down = down_axis(got, conf["mount"])
        if not down:
            raise RadarError("Not clear which axis points down. Stand exactly under it and try again. Nothing was saved.")
        pairs = []
        for z in spots[:4]:
            input("Now go to the middle of: %s. Press Enter and stay there." % z["name"])
            port.close()                               # throws away what was said on the way
            port = open_radar(args)
            got = one_person(port, args.seconds)
            box = z["box"]
            pairs.append(((statistics.median(g[0] for g in got), statistics.median(g[1 if down == "z" else 2] for g in got)),
                          ((box[0] + box[2]) / 2 - conf["radar"][0], (box[1] + box[3]) / 2 - conf["radar"][1])))
    finally:
        port.close()
    fit = fit_turn(pairs)
    if not fit:
        raise RadarError("Those places are in one line with the radar, so left and right cannot be told apart. Add a zone to one side. Nothing was saved.")
    if fit[2] > 0.8:
        raise RadarError("The places do not fit the room (%.1f m off). Measure the zones and the radar's spot again. Nothing was saved." % fit[2])
    conf.update(down=down, turn=fit[0], mirror=fit[1])
    save_json(os.path.join(folder(), "room.json"), conf)
    say("Saved. Its %s axis points down, it is turned %.0f degrees%s, and it was at most %.1f m off." % (down, fit[0], ", mirrored" if fit[1] else "", fit[2]))


def ready_room():
    conf = load_room()
    if conf.get("down") not in ("y", "z"):
        raise RadarError("Run  python3 room_radar.py axes  first, so heights are measured the right way.")
    return Room(conf)


def cmd_watch(args):
    room = ready_room()
    tracker, port, last = Tracker(room), open_radar(args), 0
    try:
        for t, kind, body, _ in listen(port, args.seconds):
            dots = targets(body) if kind == T_TARGETS else None
            if dots is None:
                continue
            tracker.update(t, [(w,) + room.place(x, y, z) for w, x, y, z in dots])
            if t - last >= 1:
                last = t
                say(time.strftime("%H:%M:%S  ") + ("   ".join("person %d at %.1f, %.1f m, height %.1f%s" % (
                    k.n, k.x, k.y, k.h, " (still, last seen %d s ago)" % (t - k.seen) if k.held else "") for k in tracker.people()) or "nobody"))
    finally:
        port.close()


def day_of(t):
    return time.strftime("%Y-%m-%d", time.localtime(t))


class Diary:
    """events.jsonl (append only) and totals-<day>.json, saved every minute so a pulled plug loses a minute."""
    def __init__(self, where):
        self.dir, self.day, self.base, self.saved = where, None, {}, 0

    def event(self, e):
        append(os.path.join(self.dir, "events.jsonl"), e)

    def tick(self, t, life):
        if day_of(t) != self.day:
            if self.day:
                self.save(life)
            self.day, life.totals = day_of(t), {}
            try:
                with open(os.path.join(self.dir, "totals-%s.json" % self.day)) as f:
                    self.base = json.load(f)
            except (OSError, ValueError):
                self.base = {}
        elif t - self.saved >= 60:
            self.saved = t
            self.save(life)

    def save(self, life):
        both = {k: round(self.base.get(k, 0) + life.totals.get(k, 0), 1) for k in set(self.base) | set(life.totals)}
        save_json(os.path.join(self.dir, "totals-%s.json" % self.day), both)


def cmd_run(args):
    room, diary, end = ready_room(), Diary(folder()), None if args.seconds is None else time.monotonic() + args.seconds
    tracker = Tracker(room)
    life = Life(room, diary.event)
    say("Recording %s. Nothing is sent to anyone. Ctrl-C stops it." % room.name)
    try:
        while end is None or time.monotonic() < end:
            port = None
            try:
                port = open_radar(args)
                for t, kind, body, _ in listen(port, None if end is None else end - time.monotonic()):
                    dots = targets(body) if kind == T_TARGETS else None
                    if dots is not None:
                        diary.tick(t, life)
                        life.update(t, tracker, tracker.update(t, [(w,) + room.place(x, y, z) for w, x, y, z in dots]))
            except RadarError as e:                    # a loose plug: that time is not counted as covered, and it tries again
                say("%s Trying again in 10 s." % e)
                time.sleep(10)
            finally:
                if port:
                    port.close()
    except KeyboardInterrupt:
        pass
    life.finish()
    if diary.day:
        diary.save(life)


def days_from(where):
    by_day = {}
    for e in read_lines(os.path.join(where, "events.jsonl")):
        by_day.setdefault(day_of(e["t"]), []).append(e)
    out = []
    for path in sorted(glob.glob(os.path.join(where, "totals-*.json"))):
        day = os.path.basename(path)[7:-5]
        with open(path) as f:
            out.append(dict(day_numbers(by_day.get(day, []), json.load(f)), day=day))
    return out, by_day


def cmd_report(args):
    conf, (days, by_day) = load_room(), days_from(folder())
    today = day_of(time.time())
    full = [d for d in days if d["day"] < today]       # a day that is not over is not compared with whole days
    if not full:
        raise RadarError("No whole day recorded yet. Leave  python3 room_radar.py run  going overnight.")
    d = full[-1]
    lines = [c["text"] for c in compare(full)]
    lines.append("Watched %d%% of the day; one person alone for %s of the time anyone was there" % (
        100 * d["covered"], "%d%%" % (100 * d["alone_share"]) if d["alone_share"] is not None else "none"))
    lines.append("Possible falls written down (nobody was alerted): %d" % d["possible_falls"])
    say("%s, %s" % (conf["name"], d["day"]))
    for x in lines:
        say("  " + x)
    path = os.path.join(folder(), "report.html")
    falls = [(e["x"], e["y"]) for e in by_day.get(d["day"], []) if e["what"] == "possible_fall"]
    with open(path, "w") as f:
        f.write(room_map(Room(conf), [], falls, "%s, %s" % (conf["name"], d["day"]), lines))
    say("Map: " + path)


def in_words(e):
    w = e["what"]
    return {"enter": "Person %s is in the room" % e.get("person"), "leave": "Person %s left" % e.get("person"),
            "lost": "Person %s was not seen again" % e.get("person"),
            "walk": "Person %s walked %s m at %s m/s%s" % (e.get("person"), e.get("meters"), e.get("pace"), "" if e.get("alone") else " (not counted: somebody else was there)"),
            "visit": "Person %s was at: %s, %s s" % (e.get("person"), e.get("zone"), e.get("seconds")),
            "long_still": "Person %s has not moved for %s min" % (e.get("person"), e.get("minutes")),
            "possible_fall": "POSSIBLE FALL, person %s (written down only, nobody is alerted)" % e.get("person")}[w]


def cmd_demo(args):
    room = Room(DEMO)
    events, _, trails = play(room, PretendRoom(room, DEMO_SCRIPT).messages())
    lines = ["%d:%02d  %s" % (e["t"] // 60, e["t"] % 60, in_words(e)) for e in events]
    say("SIMULATED: a pretend sensor in a pretend room. It shows the software working, not how good the real radar is.")
    for x in lines:
        say("  " + x)
    path = args.out or os.path.join(folder(), "demo.html")
    with open(path, "w") as f:
        f.write(room_map(room, list(trails.values()), [(e["x"], e["y"]) for e in events if e["what"] == "possible_fall"],
                         "SIMULATED: a pretend bedroom", lines, "A pretend sensor, to show the software working. It says nothing about how good the real radar is."))
    say("Map: " + path)


def main(argv=None):
    ap = argparse.ArgumentParser(description="VIGIL ceiling radar for one room. It never alerts anyone.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("demo")
    p.add_argument("--out")
    p.set_defaults(go=cmd_demo)
    p = sub.add_parser("room")
    p.add_argument("--size", required=True, help="meters, like 4x3.5")
    p.add_argument("--at", required=True, help="where the radar is, in meters from the same corner, like 2,1.75")
    p.add_argument("--mount", required=True, type=float, help="height above the floor, cm")
    p.add_argument("--name")
    p.set_defaults(go=cmd_room)
    p = sub.add_parser("zone")
    p.add_argument("kind", choices=KINDS)
    p.add_argument("box")
    p.add_argument("--name")
    p.set_defaults(go=cmd_zone)
    for name, go, seconds in (("check", cmd_check, 10), ("axes", cmd_axes, 10), ("watch", cmd_watch, None), ("run", cmd_run, None)):
        p = sub.add_parser(name)
        p.add_argument("--port")
        p.add_argument("--seconds", type=float, default=seconds)
        p.set_defaults(go=go)
    sub.add_parser("report").set_defaults(go=cmd_report)
    args = ap.parse_args(argv)
    try:
        return args.go(args) or 0
    except RadarError as e:
        say(str(e))
        return 1
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    sys.exit(main())
