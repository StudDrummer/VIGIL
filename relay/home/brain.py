#!/usr/bin/env python3
"""
HOME_BRAIN_V1: one box, with cameras, radars or both (docs/ONE_BOX.md). It runs on the relay box.

    python3 brain.py check home.json     is this home described well enough?
    python3 brain.py demo                three hours in a pretend home, no sensor needed

What comes in
    radar(room, t, dots)        ten times a second, from a radar on this box. The dots never leave the box.
    camera(room, t, people)     twice a second, from wherever that camera is analysed: a name or None, where their feet are in
                                the picture, upright or not. Never a picture.
    fall(room, sensor, t, ...)  a sensor says somebody fell
What comes out
    decisions(t)                what falls.py says should be sent. NOTHING IS SENT FROM HERE.
    days                        each person's day, per sensor, for usual.py

A home with only radars, only cameras, or a mix runs the same code. The order of importance is fixed: falls are judged first and do
not wait for names. If naming ever fails, the fall still goes out, with "someone" as the name.
Only Python's standard library is used.
"""
import argparse
import heapq
import json
import math
import os
import sys
import threading
import traceback

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, "..", "radar"))
import room_radar as rr  # noqa: E402
from falls import MAYBE, SURE, Judge  # noqa: E402
from line_up import line_up, where  # noqa: E402
from who import Home, HomeError, Who  # noqa: E402

ORDER_S = 6.0               # names wait this long, so that "left the living room" is heard before "came into the bathroom"
NEAR_M, APART_M = 0.8, 1.2  # closer than this two people may be swapped; further than this they have parted
NEAR_V, APART_V = 0.08, 0.14  # the same in a picture, as a share of its width
SAME_M, NOT_SAME_M = 1.2, 1.8  # the camera's spot and the radar's spot are one person / cannot be
CAM_GONE_S, CAM_BACK_S = 2.0, 5.0   # out of the picture / a new track this soon after, close by, is the same person
BLIND_S = 5.0               # the camera sees somebody the radar has not noticed for this long: believe the camera
ON_SIDE_S = 60.0            # lying on one side of the bed for this long says something about who it is
LOOK_S = 10.0               # how often the camera's name is passed on
FIRST_LOOK_S = 4.0          # "cannot say" counts only after the camera had this long
LINE_UP_S = 15 * 60         # try to line the two up this often, from the last LINE_UP_KEEP points
LINED_UP_S = 24 * 3600      # ... and once that worked, this often: somebody may have moved the camera
SILENT_S = 10.0             # a sensor that says nothing at all for this long is off: what it followed is no longer known
LINE_UP_KEEP = 6000
MINUTE = 60.0


class Body:
    """One person followed in one room, by its radar, its camera or both."""
    def __init__(self, n, room, t):
        self.id, self.room, self.born = "%s-%d" % (room, n), room, t
        self.track, self.cam = None, None              # the radar's Track, the camera's track id
        self.xy, self.spot, self.old = None, None, (t, None)
        self.seen = self.last = t                      # last seen by anything / last thing told to who.py
        self.cam_since, self.cam_seen, self.looked, self.off_since = None, None, -1e9, None
        self.crossed = None                            # since when this one and another seem to have each other's camera person
        self.start, self.crossed_room = None, False
        self.side = (None, t)                          # whose side of the bed they lie on, since when
        self.at_door = None                            # the door they are standing in
        self.faded, self.sums, self.minute = False, [0.0, 0.0], t


class RoomView:
    """Everything one room's sensors see, turned into bodies that appear, get a name, stand close, fade and leave."""
    def __init__(self, brain, name, conf):
        self.brain, self.name, self.sensors = brain, name, brain.home.rooms[name]
        self.doors = brain.home.next_to[name]
        self.bodies, self.n, self.near = [], 0, set()
        self.room = self.tracker = self.life = None
        self.covered, self.last_radar, self.last_cam = {}, None, None
        self.cam_doors = {d: tuple(box) for d, box in (conf.get("camera_doors") or {}).items()}
        bad = [d for d in self.cam_doors if d not in self.doors]
        if "radar" in self.sensors:
            if not conf.get("radar_room"):
                raise HomeError("%s has a radar, but its size, the radar's place and the door are not described." % name)
            self.room = rr.Room(conf["radar_room"])
            self.tracker, self.life = rr.Tracker(self.room), rr.Life(self.room, self._life)
            self.to = {}
            for z in self.room.zones:
                if z["kind"] == "door":
                    self.to[z["name"]] = z.get("to") or (self.doors[0] if len(self.doors) == 1 else None)
            bad += [d or "a door without 'to'" for d in self.to.values() if d not in self.doors]
        self.sides = {p: tuple(box) for p, box in (conf.get("sides") or {}).items()}
        if any(p not in brain.home.people for p in self.sides) or self.sides and not self.room:
            raise HomeError("%s: 'sides' gives each resident their side of the bed, in a room with a radar." % name)
        if bad:
            raise HomeError("%s: these doors do not lead to a room next to it: %s" % (name, ", ".join(bad)))
        self.waiting = {}                              # camera track -> since when it has no body
        self.fit, self.cam_path, self.radar_path, self.tried, self.why = None, [], [], None, "not tried yet"
        self.fitting, self.fitted = None, None

    # ------------------------------------------------------------ radar
    def radar(self, t, dots):
        dots = [d for d in dots if all(isinstance(v, (int, float)) and math.isfinite(v) for v in d[1:])]
        dt = 0.0 if self.last_radar is None else max(0.0, t - self.last_radar)
        if self.last_radar is not None and t < self.last_radar:
            if t > self.last_radar - 5:
                return                                 # two messages changed places
            self._radar_off(self.last_radar)           # the clock was set back: begin again rather than go deaf
            dt = 0.0
        self.last_radar = t
        if dt <= 5:
            self._cover("radar", t, dt)
        events = self.tracker.update(t, dots)
        for what, k in events:
            if what == "enter":
                self._enter(t, k)
        self.life.update(t, self.tracker, events)      # before anyone is let go, so what they did is still theirs
        for what, k in events:
            b = self._by(track=k)
            if what != "enter" and b:
                b.track = None
                if b.cam is None:
                    self._end(b, k.seen, self._radar_door(k.x, k.y, k.seen) if what == "leave" else None)
        for b in self.bodies:
            k = b.track
            if k is None:
                continue
            if not k.held:
                b.xy, b.seen = (k.x, k.y), max(b.seen, k.seen)
                if k.h >= rr.UP_M and k.seen == t:
                    self.brain.judge.upright(t, self.name, b.id)
            if not k.held:
                b.start = b.start or b.xy
                if not b.crossed_room and math.dist(b.start, b.xy) >= rr.WALK_M:
                    b.crossed_room = True
                    self._tell(t, "moved", b, None)
                self._doorway(t, b)
                self._side(t, b)
            if k.held != b.faded and b.cam is None:
                b.faded = k.held
                if not k.held:                         # two who sat still side by side, and one moves: which one?
                    for o in self.bodies:
                        if o is not b and o.faded and o.xy and math.dist(o.xy, b.xy) < APART_M:
                            self.near.add(frozenset((o.id, b.id)))
                self._tell(t, "faded", b, k.held)
            self._time(t, min(dt, 2.0), b)
        alone = [b for b in self.bodies if b.track and not b.track.held]
        if "camera" in self.sensors and len(alone) == 1 and len(self.tracker.people()) == 1 and alone[0].track.seen == t:
            self.radar_path.append((t,) + alone[0].xy)
            del self.radar_path[:-LINE_UP_KEEP]
        self._pairs(t)

    def _doorway(self, t, b):
        """Went to a door and came back? See Who.doorway."""
        z = self.room.zone(b.xy[0], b.xy[1], "door")
        if z and t - b.born > 5:
            b.at_door = self.to[z["name"]]
        elif b.at_door and not self.room.zone(b.xy[0], b.xy[1], "door", rr.DOOR_M):
            self._tell(t, "doorway", b, b.at_door)
            b.at_door, b.looked = None, -1e9

    def _side(self, t, b):
        mine = next((p for p, (x0, y0, x1, y1) in self.sides.items() if x0 <= b.xy[0] <= x1 and y0 <= b.xy[1] <= y1 and b.track.h < rr.UP_M), None)
        if mine != b.side[0]:
            b.side = (mine, t)
        elif mine and t - b.side[1] >= ON_SIDE_S:
            b.side = (mine, t)
            self._tell(t, "habit", b, mine)            # who.py counts it once

    def _enter(self, t, k):
        """The radar follows somebody new. Perhaps the camera already does."""
        free = [b for b in self.bodies if b.track is None]
        at = {b.id: self._cam_xy(b) for b in free}
        near = [b for b in free if at[b.id] and math.dist(at[b.id], (k.x, k.y)) <= SAME_M]
        if not near and len(free) == 1 and at[free[0].id] is None and len(self.tracker.people()) == 1:
            near = free
        b = min(near, key=lambda b: math.dist(at[b.id] or (k.x, k.y), (k.x, k.y))) if near else None
        if b is None:
            b = self._new(k.born, self._radar_door(k.start[0], k.start[1], k.born))
        b.track, b.xy, b.seen = k, (k.x, k.y), t

    def _radar_door(self, x, y, t):
        z = self.room.zone(x, y, "door", rr.DOOR_M)
        return self.to[z["name"]] if z else None

    def _life(self, e):
        """Something room_radar noticed. A possible fall is judged at once; the rest waits for a name."""
        b = next((b for b in self.bodies if b.track and b.track.n == e.get("person")), None)
        if e["what"] == "possible_fall":
            self.brain.fall(self.name, "radar", self.last_radar, MAYBE, body=b.id if b else None)
        if b and e["what"] in ("walk", "visit", "possible_fall"):
            self.brain.facts.append((e["t"], b.id, dict(e)))

    def _time(self, t, dt, b):
        """Seconds present and moving, written down once a minute."""
        t0, xy = b.old
        if xy is None or t - t0 >= 1.0:
            b.moving = bool(xy) and not b.track.held and math.dist(xy, b.xy) / (t - t0) >= rr.MOVING_MS
            b.old = (t, b.xy)
        b.sums[0] += dt
        b.sums[1] += dt if getattr(b, "moving", False) else 0.0
        if t - b.minute >= MINUTE:
            self._write_time(b, t)

    def _write_time(self, b, t):
        if b.sums[0]:
            self.brain.facts.append((b.minute, b.id, {"what": "time", "t": b.minute, "present": b.sums[0], "active": b.sums[1]}))
        b.sums, b.minute = [0.0, 0.0], t

    # ------------------------------------------------------------ camera
    def camera(self, t, people):
        """people: [{"id": track, "name": resident or None, "spot": (u, v) or None, "up": True, False or None}]"""
        if self.last_cam is not None and t < self.last_cam:
            if t > self.last_cam - 5:
                return
            self._cam_off()
            self.last_cam = None
        if self.last_cam is not None and t - self.last_cam <= 5:
            self._cover("camera", t, t - self.last_cam)
        self.last_cam = t
        here = {}
        for p in people:
            if p.get("id") is not None:
                here[p["id"]] = p
        for b in list(self.bodies):
            if b.cam is not None and b.cam in here:
                self._seen_by_camera(t, b, here[b.cam])
            elif b.cam is not None and t - b.cam_seen > CAM_GONE_S and (b.track or t - b.cam_seen > CAM_BACK_S):
                b.cam = None
                if b.track is None:
                    self._end(b, b.cam_seen, self._cam_door(b.spot))
        self._uncross(t)
        taken = {b.cam for b in self.bodies if b.cam is not None}
        self.waiting = {i: self.waiting.get(i, t) for i in here if i not in taken}
        for i in list(self.waiting):
            b = self._body_for(t, i, here[i], len(self.waiting))
            if b:
                del self.waiting[i]
                b.cam, b.cam_since, b.off_since = i, t if b.cam_since is None or b.cam is None else b.cam_since, None
                self._seen_by_camera(t, b, here[i])
        if self.tracker and len(here) == 1:
            p = next(iter(here.values()))
            if p.get("spot"):
                self.cam_path.append((t,) + tuple(p["spot"]))
                del self.cam_path[:-LINE_UP_KEEP]
        if not self.tracker:
            self._pairs(t)

    def _body_for(self, t, i, p, unmatched):
        xy = where(self.fit, *p["spot"]) if self.fit and p.get("spot") else None
        lost = [b for b in self.bodies if b.cam is not None and b.cam_seen < t and t - b.cam_seen <= CAM_BACK_S]
        if p.get("spot"):                              # the camera gave the same person a new number
            lost = [b for b in lost if b.spot and math.dist(b.spot, p["spot"]) <= 0.25]
        if lost:
            return max(lost, key=lambda b: b.cam_seen)
        if self.tracker:
            free = [b for b in self.bodies if b.cam is None and b.track]
            if xy:
                near = [b for b in free if b.xy and math.dist(b.xy, xy) <= SAME_M]
                if near:
                    return min(near, key=lambda b: math.dist(b.xy, xy))
            elif len(free) == 1 and unmatched == 1 and len(self.bodies) == 1:
                return free[0]                         # one person on each side: that is the same one
            if t - self.waiting[i] < BLIND_S or (not xy and self.bodies):
                return None                            # wait: the radar may notice them yet, or nobody can tell who is who
        return self._new(t, self._cam_door(p.get("spot")))

    def _seen_by_camera(self, t, b, p):
        b.cam_seen = b.seen = t
        if p.get("spot"):
            b.spot = tuple(p["spot"])
        if p.get("up"):
            self.brain.judge.upright(t, self.name, b.id)
        if b.faded:
            b.faded = False
            self._tell(t, "faded", b, False)
        xy = self._cam_xy(b)
        if b.track and not b.track.held and xy and b.xy:       # still the same person as the radar's?
            if math.dist(xy, b.xy) <= NOT_SAME_M:
                b.off_since = None
            elif b.off_since is None:
                b.off_since = t
            elif t - b.off_since > 2:
                b.cam, b.off_since, b.spot = None, None, None
                return
        if t - b.looked >= LOOK_S and (p.get("name") or t - b.cam_since >= FIRST_LOOK_S):
            b.looked = t
            self._tell(t, "look", b, (p.get("name"), (self.name, b.cam)))

    def _uncross(self, t):
        """Two people side by side: does each radar person really have their own camera person? Judged for both at once."""
        two = [(b, self._cam_xy(b)) for b in self.bodies if b.track and not b.track.held and b.cam_seen == t]
        two = [(b, xy) for b, xy in two if xy]
        for i, (a, pa) in enumerate(two):
            for b, pb in two[i + 1:]:
                if math.dist(a.xy, pa) + math.dist(b.xy, pb) - math.dist(a.xy, pb) - math.dist(b.xy, pa) < 0.6:
                    if a.crossed and a.crossed[1] is b:
                        a.crossed = None
                elif not a.crossed or a.crossed[1] is not b:
                    a.crossed = (t, b)
                elif t - a.crossed[0] >= 1.5:
                    a.cam, b.cam, a.spot, b.spot, a.crossed = b.cam, a.cam, b.spot, a.spot, None
                    for x in (a, b):
                        x.cam_since, x.looked = t, -1e9
                        self._tell(t, "unlook", x, None)

    def _cam_xy(self, b):
        return where(self.fit, *b.spot) if self.fit and b.spot and b.cam is not None else None

    def _cam_door(self, spot):
        if not spot:
            return self.doors[0] if len(self.doors) == 1 and not self.cam_doors else None
        for d, (x0, y0, x1, y1) in self.cam_doors.items():
            if x0 <= spot[0] <= x1 and y0 <= spot[1] <= y1:
                return d
        return None

    def quiet(self, t):
        """Called every second. A sensor that went silent must not leave people standing in the room for ever."""
        if self.last_radar is not None and t - self.last_radar > SILENT_S:
            self._radar_off(self.last_radar)
            self.last_radar = None
        if self.last_cam is not None and t - self.last_cam > SILENT_S:
            self._cam_off()
            self.last_cam = None

    def _radar_off(self, t):
        self.life.finish()
        self.tracker = rr.Tracker(self.room)
        for b in [b for b in self.bodies if b.track]:
            b.track = None
            if b.cam is None:
                self._end(b, b.seen, None)

    def _cam_off(self):
        self.waiting = {}
        for b in [b for b in self.bodies if b.cam is not None]:
            b.cam = None
            if b.track is None:
                self._end(b, b.cam_seen, None)

    def try_line_up(self, t):
        """Takes some seconds on the box, so it runs beside everything else and only its answer is picked up here."""
        if not self.tracker or "camera" not in self.sensors:
            return
        if self.fitting:
            if self.fitting[0].is_alive():
                return
            (fit, self.why), self.fitting = self.fitting[1][0], None
            if fit and (self.fit is None or fit["error"] <= self.fit["error"] * 1.2 or t - self.fitted > 3 * LINED_UP_S):
                self.fit, self.fitted = fit, t
        if self.tried is None or t - self.tried >= (LINED_UP_S if self.fit else LINE_UP_S):
            self.tried, answer, cam, rad = t, [(None, "it broke off")], list(self.cam_path), list(self.radar_path)

            def work():
                answer[0] = line_up(cam, rad)
            self.fitting = (threading.Thread(target=work, daemon=True), answer)
            self.fitting[0].start()
            if not self.brain.beside:
                self.fitting[0].join()

    # ------------------------------------------------------------ both
    def _new(self, t, door):
        self.n += 1
        b = Body(self.n, self.name, t)
        self.bodies.append(b)
        self._tell(t, "born", b, door)
        return b

    def _end(self, b, t, door):
        for pair in [p for p in self.near if b.id in p]:
            self.near.discard(pair)
            other = next(x for x in self.bodies if x.id in pair and x is not b)
            self._tell(t, "close", b, other)
        self._write_time(b, t)
        self.bodies.remove(b)
        self._tell(t, "gone", b, door)

    def _pairs(self, t):
        """Who stood so close to whom that a sensor may have mixed them up?"""
        meters = self.tracker is not None
        for i, a in enumerate(self.bodies):
            for b in self.bodies[i + 1:]:
                pa, pb = (a.xy, b.xy) if meters else (a.spot, b.spot)
                if not pa or not pb:
                    continue
                d, pair = math.dist(pa, pb), frozenset((a.id, b.id))
                if d < (NEAR_M if meters else NEAR_V):
                    self.near.add(pair)
                elif d > (APART_M if meters else APART_V) and pair in self.near:
                    self.near.discard(pair)
                    self._tell(t, "close", a, b)
                    a.looked = b.looked = -1e9         # ask the camera again

    def _tell(self, t, what, b, more):
        b.last = max(b.last, t)                        # for one body, things are told in the order they happened
        self.brain.later(b.last, what, b.id, more.id if isinstance(more, Body) else more, self.name)

    def _by(self, track):
        return next((b for b in self.bodies if b.track is track), None)

    def _cover(self, sensor, t, dt):
        key = (rr.day_of(t), sensor)
        self.covered[key] = self.covered.get(key, 0.0) + dt


class Brain:
    """t is always a steady clock: the time of day when the box started, plus time.monotonic() since then. The Pi has no clock of
    its own and corrects the time of day while it runs."""
    def __init__(self, conf, beside=True):
        self.home, self.beside = Home(conf), beside    # beside=False: wait for the slow work (for tests)
        self.who = Who(self.home)
        self.judge = Judge()
        self.rooms = {r: RoomView(self, r, (conf.get("details") or {}).get(r) or {}) for r, s in self.home.rooms.items() if s}
        self.facts, self.names, self.errors = [], {}, []
        self.queue, self.no, self.told = [], 0, None
        self.out = []
        self.days = {}                                 # person -> {day -> {"bath radar": numbers}}
        self.lost_names, self.keep_settled = 0, None   # keep_settled: a list to copy every settled name into (simulations)

    # ------------------------------------------------------------ in
    def radar(self, room, t, dots):
        self.rooms[room].radar(t, dots)

    def camera(self, room, t, people):
        known = set(self.home.people)
        self.rooms[room].camera(t, [dict(p, name=p.get("name") if p.get("name") in known else None) for p in people])

    def fall(self, room, sensor, t, strength=SURE, body=None, cam=None):
        """cam: the camera's track id, when the camera reports the fall."""
        if body is None and cam is not None:
            body = next((b.id for b in self.rooms[room].bodies if b.cam == cam), None)
        self.out += self.judge.report(t, room, sensor, strength, body)

    def later(self, t, what, body, more, room):
        self.no += 1
        heapq.heappush(self.queue, (t, self.no, what, body, more, room))

    # ------------------------------------------------------------ out
    def decisions(self, t):
        """Call once a second. Falls first; then names, which may be late but may not be in the way."""
        out, self.out = self.out + self.judge.tick(t), []
        for d in out:
            d["name"] = self.name(d["who"])
        try:
            self._names(t)
            for r in self.rooms.values():
                r.quiet(t)
                r.try_line_up(t)
        except Exception:                              # a mistake in naming must never stop the next fall from being judged
            self.errors.append((t, traceback.format_exc()))
            del self.errors[:-20]
            self._start_names_again(t)
        return out

    def name(self, body):
        try:
            return self.who.name(body) if body in self.who.seg else None
        except Exception:
            self.errors.append((0, traceback.format_exc()))
            return None

    def _names(self, t, everything=False):
        while self.queue and (everything or self.queue[0][0] <= t - ORDER_S):
            at, _, what, body, more, room = heapq.heappop(self.queue)
            if what == "born":
                self.who.born(body, at, room, more)
            elif body not in self.who.seg:
                continue
            elif what == "look":
                self.who.look(body, more[0], source=more[1])
            elif what == "habit":
                self.who.habit(body, more)
            elif what == "moved":
                self.who.moved(body)
            elif what == "unlook":
                self.who.unlook(body)
            elif what == "faded":
                self.who.faded(body, more, at)
            elif what == "doorway":
                self.who.doorway(body, at, more)
            elif what == "close" and more in self.who.seg:
                self.who.close(body, more, at)
            elif what == "gone":
                self.who.gone(body, at, more)
        if self.told is None or t - self.told >= 60 or everything:
            self.told = t
            self.who.tick(t)
            self._settle()

    def _start_names_again(self, t):
        """Forget who is who and begin afresh with the people in view now."""
        self.lost_names += 1
        self.queue, self.who = [], Who(self.home)
        for r in self.rooms.values():
            for b in r.bodies:
                self.who.born(b.id, t, r.name, None)
                b.looked, b.last = -1e9, t
            r.near = set()

    def _settle(self):
        """Names that can no longer change are handed to what those people did."""
        if self.keep_settled is not None:
            self.keep_settled += self.who.settled
        for body, _, a, b, name, _ in self.who.settled:
            self.names.setdefault(body, []).append((a, b, name))
        self.who.settled = []
        keep = []
        for fact in self.facts:
            at, body, e = fact
            if body in self.names and not any(k == body for k in self.who.seg) and not any(p["seg"] == body for p in self.who.pieces.values()):
                start = at - e.get("seconds", 0)
                who = {n for a, b, n in self.names[body] if a <= at + 1 and b >= start - 1 and b > a}
                self._store(e, body, who.pop() if len(who) == 1 else None)
            else:
                keep.append(fact)
        self.facts = keep
        waiting = {f[1] for f in keep} | set(self.who.seg) | {p["seg"] for p in self.who.pieces.values()}
        self.names = {b: v for b, v in self.names.items() if b in waiting}

    def _store(self, e, body, name):
        room = body.rsplit("-", 1)[0]
        day = rr.day_of(e["t"])
        box = self.days.setdefault(name or "", {}).setdefault(day, {}).setdefault(room + " radar", {"events": [], "present": 0.0, "active": 0.0})
        if e["what"] == "time":
            box["present"] += e["present"]
            box["active"] += e["active"]
        else:
            box["events"].append(dict(e, alone=True))  # "alone" meant "we know whose it is"; now the name says so

    def add_day(self, person, day, source, numbers):
        """A day's numbers that were worked out elsewhere, such as the camera server's pace for this person."""
        self.days.setdefault(person, {}).setdefault(day, {})[source] = {"ready": dict(numbers)}

    def person_days(self, person):
        """[{"day", "sources": {source: numbers}}], oldest first, ready for usual.compare()."""
        everyone = {d for p in self.days.values() for d in p}
        out = []
        for day in sorted(everyone):
            sources = {}
            for src in {s for p in self.days.values() for s in p.get(day, {})}:
                mine = self.days.get(person, {}).get(day, {}).get(src, {"events": [], "present": 0.0, "active": 0.0})
                if "ready" in mine:
                    sources[src] = mine["ready"]
                    continue
                boxes = [p.get(day, {}).get(src) for p in self.days.values()]
                if any(b and "ready" in b for b in boxes):
                    continue
                room, sensor = src.rsplit(" ", 1)
                total = sum(b["present"] for b in boxes if b)
                unnamed = (self.days.get("", {}).get(day, {}).get(src) or {"present": 0.0})["present"]
                n = rr.day_numbers(mine["events"], {"covered": self.rooms[room].covered.get((day, sensor), 0.0), "present": mine["present"],
                                                    "alone": mine["present"], "active": mine["active"]})
                kinds = {z["kind"] for z in self.rooms[room].room.zones}
                for key, kind in (("bed_h", "bed"), ("night_bed_exits", "bed"), ("toilet_visits", "toilet")):
                    if kind not in kinds:
                        n[key] = None                  # a room without a bed says nothing about sleep
                sources[src] = dict(n, present_h=round(mine["present"] / 3600, 2), named=round(1 - unnamed / total, 3) if total else 1.0)
            out.append({"day": day, "sources": sources})
        return out

    def finish(self, t):
        for r in self.rooms.values():
            if r.life:
                r.life.finish()
            for b in list(r.bodies):
                r._end(b, b.seen, None)
        self._names(t, everything=True)
        self.who.tick(t + 1e9)
        self._settle()


def sentence(d):
    """For somebody followed by radar the name came from a camera in another room, and up to 1 name in 20 may be wrong. So an alert says
    "most likely", and the family looks after whoever is in that room."""
    who = "Someone, most likely %s," % d["name"] if d["name"] else "Someone"
    return {"alert": "%s may have fallen in the %s (%s)", "confirmed": "%s in the %s: the other sensor saw it too (%s)",
            "got_up": "%s is up again in the %s (%s)"}[d["do"]] % (who, d["room"], d["why"])


def package(home):
    """What this home can and cannot expect, in plain words."""
    cams, radars = ([r for r, s in home.rooms.items() if kind in s] for kind in ("camera", "radar"))
    out = ["Cameras: %s. Radars: %s. Rooms nobody watches: %s." % (
        ", ".join(cams) or "none", ", ".join(radars) or "none", ", ".join(r for r, s in home.rooms.items() if not s) or "none")]
    if not cams and len(home.people) > 1:
        out.append("Radars alone cannot tell %s apart. Falls are watched, but nobody gets personal numbers." % " and ".join(home.people))
    if not cams and len(home.people) == 1:
        out.append("With one resident the radars know it is %s, except while visitors are there." % home.people[0])
    if cams and radars:
        unseen = [r for r in radars if r not in cams and not any(n in cams for n in home.next_to[r])]
        if unseen and len(home.people) > 1:
            out.append("No camera sees the doors of: %s. Names there will often be \"someone\"." % ", ".join(unseen))
    return out


def read_home(path):
    try:
        with open(path) as f:
            conf = json.load(f)
    except OSError:
        raise HomeError("There is no file %s." % path)
    except ValueError as e:
        raise HomeError("%s is not valid JSON: %s" % (path, e))
    if not isinstance(conf, dict):
        raise HomeError("%s should hold one home: {\"people\": [...], \"rooms\": {...}, \"doors\": [...]}" % path)
    return conf


def main(argv=None):
    ap = argparse.ArgumentParser(description="VIGIL one box. It sends nothing to anyone.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("check")
    p.add_argument("file")
    p = sub.add_parser("demo")
    p.add_argument("--out")
    args = ap.parse_args(argv)
    try:
        if args.cmd == "check":
            brain = Brain(read_home(args.file))
            print("This home is described well enough.")
            print("\n".join("  " + x for x in package(brain.home)))
        else:
            import sim_home
            sim_home.demo(args.out)
        return 0
    except HomeError as e:
        print(e)
        return 1


if __name__ == "__main__":
    sys.exit(main())
