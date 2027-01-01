"""
WHO_V1: who is in which room, when only some sensors can tell (docs/ONE_BOX.md).

A camera can put a name to a person. A radar sees that somebody is there, never who. This file carries the name from one to
the other: "the camera saw Ana walk to the bathroom door, and one second later somebody appeared in the bathroom".

It keeps several complete stories of who is where, each with a weight, instead of one guess that later turns out wrong:
  - a person is in one place at a time, and moves between rooms through doors;
  - two people who stood close together may have been swapped by the sensor, so both stories are kept from there on;
  - a later look ("the one who came out is Raj") corrects the earlier bathroom visit too, for two hours afterwards.
A name is given only when the stories agree to at least SURE. Otherwise the answer is "someone", which is a fine answer.

Walking pace is never used to decide who somebody is. VIGIL measures pace against a person's own usual, and a person who slowed
down must not turn into their partner.

Every number below is a first guess written before any real data. Only Python's standard library is used (it runs on the box).
"""
import heapq
import math

OUTSIDE = "outside"
SURE = 0.95                 # a name is used only from here up
LATER_S = 2 * 3600          # how long a later look may still correct what was seen before
KEEP, DROP = 60, 10.0       # most stories kept, and how far (in log) behind the best one a story is given up

STEP_S = 4.0                # seconds to get from one door to the next
STAY_S = 30 * 60            # ... or they stayed a while in a room nobody watches
AWAY_S = 4 * 3600           # ... or they were out of the house
QUICK, QUICK_OUT = 0.5, 0.05  # share of people who are seen again quickly: from an unwatched room / from outside
MISSED = 0.05               # was in a watched room without being noticed
WRONG_DOOR = 0.05           # appeared at a different door than the one they used
NO_DOOR = 0.10              # appeared in the middle of the room without having been there
NEW_PER_S = 1 / 86400.0     # a new visitor: one a day
LET_IN = 0.05               # ... and far fewer when nobody is at home to open the door
VISIT_S, STAYS_OVER = 2 * 3600, 0.05  # a visitor goes home after about two hours; a few stay for days
UNKNOWN_PER_S = 1 / 600.0   # nobody has been seen yet since the start
LEFT_UNSEEN = (0.002, 0.10)  # the old place turns out to be empty: while it was being seen / when it had already faded
EMPTY_MOVES = 0.05          # a place believed empty starts moving again, or walks out of the door
VANISHED = 0.2              # a real person who disappears in the middle of a room, where a reflection always does
GHOST_PER_S = 2 / 86400.0   # a radar sees somebody in the middle of an empty room (a fan, a curtain, a reflection): two a day
SPLIT_PER_S = 4 / 86400.0   # the sensor loses somebody who is right there and starts again, leaving an empty place behind
GHOST_AT_DOOR = 0.05        # ... and far fewer of them start at a door
SWAP = 0.15                 # two people who stood close were swapped
TURNED = 0.5                # somebody reached the door just as another came in: whom does the sensor follow now?

HABIT = 0.90                # how often a couple keeps to their own sides of the bed
LOOK_WRONG = 0.05           # the camera gives a resident another resident's name
LOOK_UNSURE = 0.30          # the camera sees a resident and cannot say who
VISITOR_NAMED = 0.10        # the camera gives a visitor a resident's name
EMPTY = ""                  # the label of a place where nobody is


class HomeError(Exception):
    pass


class Home:
    """{"people": ["Ana"], "rooms": {"living": ["camera"], "bath": ["radar"], "hall": []}, "doors": [["living", "hall"], ...]}
    A room without a sensor is fine and worth naming: it is where people are when nobody sees them."""
    def __init__(self, conf):
        self.people = [str(p).strip() for p in conf.get("people", [])]
        self.rooms = {str(r): list(s) for r, s in (conf.get("rooms") or {}).items()}
        if len(set(self.people)) != len(self.people) or any(not p or p.startswith("?") for p in self.people):
            raise HomeError("Every person needs a name of their own, and a name cannot start with a question mark.")
        if not any(self.rooms.values()):
            raise HomeError("The home needs at least one room with a camera or a radar.")
        if OUTSIDE in self.rooms:
            raise HomeError("'%s' is kept for the street. Call the room something else." % OUTSIDE)
        for r, sensors in self.rooms.items():
            if any(s not in ("camera", "radar") for s in sensors) or len(set(sensors)) != len(sensors):
                raise HomeError("%s: a room has a camera, a radar, both or neither." % r)
        self.next_to = {r: [] for r in list(self.rooms) + [OUTSIDE]}
        for a, b in conf.get("doors", []):
            for r in (a, b):
                if r not in self.next_to:
                    raise HomeError("A door leads to '%s', which is not one of the rooms." % r)
            if a == b:
                raise HomeError("A door has to join two different rooms.")
            if b not in self.next_to[a]:
                self.next_to[a].append(b)
                self.next_to[b].append(a)
        self.ways = {(a, b): self._way(a, b) for a in self.next_to for b in self.next_to}
        cut = [r for r in self.rooms if self.ways[(OUTSIDE, r)] is None]
        if cut:
            raise HomeError("There is no way from outside to: %s. Add the doors in between." % ", ".join(sorted(cut)))

    def watched(self, room):
        return bool(self.rooms.get(room))

    def _way(self, a, b):
        """(log chance of not being noticed on the way, number of steps, the last room before b) for the likeliest way."""
        best, queue = {}, [(0.0, 0, a, None)]
        while queue:
            cost, steps, room, last = heapq.heappop(queue)
            if room in best:
                continue
            best[room] = (-cost, steps, last)
            if room == b:
                break
            unseen = -math.log(MISSED) if self.watched(room) and room != a else 0.0      # passed through, and no sensor noticed
            for n in self.next_to[room]:
                if n not in best:
                    heapq.heappush(queue, (cost + unseen, steps + 1, n, room))
        return best.get(b)


class Story:
    """One version of events. live: {piece: label}. at: {label: (room, came from, when)}. past: {piece: {label: chance}}."""
    __slots__ = ("w", "live", "at", "past")

    def __init__(self, w, live, at, past):
        self.w, self.live, self.at, self.past = w, live, at, past

    def copy(self, more=0.0):
        return Story(self.w + more, dict(self.live), dict(self.at), dict(self.past))

    def key(self):
        return tuple(sorted(self.live.items())), tuple(sorted(self.at.items(), key=lambda i: i[0]))


def is_visitor(label):
    return label.startswith("?")


class Who:
    """Tell it what the sensors saw; ask it who that was. `seg` is any name for one person followed by one room's sensors."""
    def __init__(self, home):
        self.home = home
        self.stories = [Story(0.0, {}, {p: (None, None, 0.0) for p in home.people}, {})]
        self.seg = {}                                  # seg -> its piece now (a new piece starts whenever a swap was possible)
        self.pieces = {}                               # piece -> {"seg", "room", "from", "to", "looks", "faded"}
        self.came = {}                                 # visitor -> when they came
        self.n, self.t = 0, None
        self.settled = []                              # finished pieces: (seg, room, from, to, name or None, chance)

    # ------------------------------------------------------------ what the sensors saw
    def born(self, seg, t, room, door=None):
        """Somebody appeared in `room`. door: the room behind the door they appeared at, or None for the middle of the room."""
        if seg in self.seg:
            raise ValueError("%s is already there" % (seg,))
        if not self.home.watched(room):
            raise ValueError("%s has no sensor" % room)
        self._wait(t)
        p, out = self._piece(seg, t, room), []
        for s in self.stories:
            on = {label: q for q, label in s.live.items() if label != EMPTY}
            for label, place in s.at.items():
                if label not in on:
                    out.append(self._put(s, p, label, self._arrive(place, t, room, door)))
            for label, q in on.items():                # they are still "there" in another place: then that place is empty by now
                old = self.pieces[q]
                if is_visitor(label):
                    continue
                if old["room"] == room:
                    more = math.log(SPLIT_PER_S * (GHOST_AT_DOOR if door else 1))
                else:
                    way = self.home.ways[(old["room"], room)]
                    more = math.log(LEFT_UNSEEN[old["faded"]] / STAY_S) + way[0] + self._door(door, way[2])
                new = self._put(s, p, label, more)
                new.live[q] = EMPTY
                out.append(new)
            out.append(self._put(s, p, EMPTY, math.log(GHOST_PER_S * (GHOST_AT_DOOR if door else 1))))
            way = self.home.ways[(OUTSIDE, room)]
            self.came["?%d" % p] = t
            at_home = any(q in on or s.at[q][0] != OUTSIDE for q in self.home.people)
            out.append(self._put(s, p, "?%d" % p, math.log(NEW_PER_S * (1 if at_home else LET_IN)) + way[0]
                                 + (0.0 if door in (None, way[2]) else math.log(WRONG_DOOR))))
        self._keep(out)

    def look(self, seg, name, much=1.0, source=None):
        """The camera looked at them and said a resident's name, or None for "cannot say". However long it looks, one visit counts
        as one look: if the light is bad, the hundredth answer is as wrong as the first. Different answers water each other down.
        source: which camera track said it. When that track turns out to belong to another seg now, its look moves there instead of
        counting twice."""
        p = self.seg[seg]
        if name is not None and name not in self.home.people:
            raise ValueError("%s does not live here" % name)
        for q, i in self.pieces.items():
            if source is not None and q != p and source in i["looks"]:
                self._relook(q, {k: v for k, v in i["looks"].items() if k != source})
        looks = {k: dict(v) for k, v in self.pieces[p]["looks"].items()}
        mine = looks.setdefault(source, {})
        mine[name] = mine.get(name, 0.0) + max(0.0, much)
        self._relook(p, looks)
        self._keep(self.stories)

    def unlook(self, seg):
        """Those looks were at somebody else: the camera's person had been joined to the wrong radar person."""
        self._relook(self.seg[seg], {})
        self._keep(self.stories)

    def _relook(self, p, looks):
        """Weigh every story by what the camera now says about this piece instead of what it said before."""
        old, self.pieces[p]["looks"] = self.pieces[p]["looks"], looks
        labels = {s.live[p] for s in self.stories if p in s.live} | {x for s in self.stories for x in s.past.get(p, {})}
        change = {x: math.exp(self._looks(looks, x) - self._looks(old, x)) for x in labels}
        for s in self.stories:
            if p in s.live:
                s.w += math.log(change[s.live[p]])
            elif p in s.past:
                new = {x: c * change[x] for x, c in s.past[p].items()}
                total = sum(new.values())
                s.w += math.log(total)
                s.past[p] = {x: c / total for x, c in new.items()}

    def habit(self, seg, name):
        """They lay down where `name` always sleeps. Once per bed visit; it is a habit, not proof."""
        p, others = self.seg[seg], max(1, len(self.home.people) - 1)
        if name not in self.home.people:
            raise ValueError("%s does not live here" % name)
        if name in self.pieces[p]["habit"]:
            return
        self.pieces[p]["habit"].append(name)
        for s in self.stories:
            s.w += math.log(HABIT if s.live[p] == name else (1 - HABIT) / others)
        self._keep(self.stories)

    def close(self, a, b, t, swap=SWAP):
        """Two people stood so close that the sensor may have swapped them. Call it when they part."""
        pa, pb, out = self.seg[a], self.seg[b], []
        na, nb = (self._piece(x, t, self.pieces[q]["room"], self.pieces[q]["faded"]) for x, q in ((a, pa), (b, pb)))
        for s in self.stories:
            la, lb = s.live[pa], s.live[pb]
            for x, y, chance in ((la, lb, 1 - swap), (lb, la, swap)):
                if chance > 0:
                    new = s.copy(math.log(chance))
                    del new.live[pa], new.live[pb]
                    new.past[pa], new.past[pb] = {la: 1.0}, {lb: 1.0}
                    new.live[na], new.live[nb] = x, y
                    out.append(new)
        for q in (pa, pb):
            self.pieces[q]["to"] = t
        self._keep(out)

    def doorway(self, seg, t, door):
        """Somebody went to the door to `door` and now walks back into the room. Or they left, another came in at that moment, and
        the sensor took one for the other. Likely only if another person could be right there."""
        self._taken_over(seg, t, door)

    def faded(self, seg, still=True, t=None):
        """The sensor lost sight of someone who did not leave (still=True), or sees them move again (still=False). If that place was
        empty in truth, somebody must have come in unnoticed."""
        p = self.seg[seg]
        if self.pieces[p]["faded"] and not still and any(s.live[p] == EMPTY for s in self.stories):
            self._taken_over(seg, self.t if t is None else t, None)
        self.pieces[self.seg[seg]]["faded"] = bool(still)

    def _taken_over(self, seg, t, door):
        self._wait(t)
        p, out = self.seg[seg], []
        room = self.pieces[p]["room"]
        new = self._piece(seg, t, room, self.pieces[p]["faded"])
        self.pieces[p]["to"] = t
        for s in self.stories:
            was, on = s.live[p], set(s.live.values())
            s.past[p] = {was: 1.0}
            del s.live[p]
            if was != EMPTY and door is None:
                out.append(self._put(s, new, was, 0.0))
                continue
            left = 1.0
            for label, place in s.at.items():
                if label in on:
                    continue
                chance = min(1.0, STEP_S * math.exp(self._arrive(place, t, room, door))) * (1 if was == EMPTY else TURNED)
                left -= chance
                other = self._put(s, new, label, math.log(chance))
                if was == EMPTY or is_visitor(was) and door == OUTSIDE:
                    other.at.pop(was, None)
                else:
                    other.at[was] = (door, room, t)
                out.append(other)
            out.append(self._put(s, new, was, math.log(EMPTY_MOVES if was == EMPTY else max(0.1, left))))
        self._keep(out)

    def moved(self, seg):
        """They crossed the room. Reflections do not."""
        p = self.seg[seg]
        for s in self.stories:
            s.w += math.log(EMPTY_MOVES) if s.live[p] == EMPTY else 0.0
        self._keep(self.stories)

    def gone(self, seg, t, door=None):
        """They went through the door to `door`, or (None) were lost in the middle of the room, where they probably still are."""
        p = self.seg.pop(seg)
        room = self.pieces[p]["room"]
        self.pieces[p]["to"] = t
        for s in self.stories:
            label = s.live.pop(p)
            s.past[p] = {label: 1.0}
            if label == EMPTY:
                s.w += math.log(EMPTY_MOVES) if door else 0.0
                continue
            s.w += 0.0 if door else math.log(VANISHED)
            if is_visitor(label) and door == OUTSIDE:
                s.at.pop(label, None)                  # a visitor who comes back is a new visitor
            else:
                s.at[label] = (door, room, t) if door else (room, None, t)
        self._keep(self.stories)

    def tick(self, t):
        """Finish what can no longer change. Call it every few minutes."""
        self._wait(t)
        done = [p for p, i in self.pieces.items() if i["to"] is not None and t - i["to"] >= LATER_S]
        for p in sorted(done):
            i, chances = self.pieces.pop(p), self._past(p)
            for s in self.stories:
                s.past.pop(p, None)
            label, chance = max(chances.items(), key=lambda c: c[1])
            name = label if chance >= SURE and label in self.home.people else None
            self.settled.append((i["seg"], i["room"], i["from"], i["to"], name, chance))

    # ------------------------------------------------------------ answers
    def chances(self, seg):
        """{name: chance} for somebody who is there now. Visitors together are "?"; an empty place is ""."""
        p, out = self.seg[seg], {}
        for s, w in self._weights():
            label = "?" if is_visitor(s.live[p]) else s.live[p]
            out[label] = out.get(label, 0.0) + w
        return out

    def name(self, seg):
        """A resident's name when sure, otherwise None ("someone")."""
        label, chance = max(self.chances(seg).items(), key=lambda c: c[1])
        return label if chance >= SURE and label in self.home.people else None

    def where(self, person):
        """{room: chance} of where a resident is now. None: not seen since the start."""
        out = {}
        for s, w in self._weights():
            room = next((self.pieces[q]["room"] for q, label in s.live.items() if label == person), s.at[person][0])
            out[room] = out.get(room, 0.0) + w
        return out

    # ------------------------------------------------------------ inside
    def _piece(self, seg, t, room, faded=False):
        self.n += 1
        self.pieces[self.n] = {"seg": seg, "room": room, "from": t, "to": None, "looks": {}, "habit": [], "faded": faded}
        self.seg[seg] = self.n
        return self.n

    @staticmethod
    def _put(s, piece, label, more):
        new = s.copy(more)
        new.live[piece] = label
        if label == EMPTY:
            return new
        new.at[label] = (None, None, 0.0)              # while they are live, `live` says where they are
        return new

    def _missing(self, place, t):
        """(chance that somebody last known at `place` is still not seen by t, and how fast that chance is falling). Most people
        turn up quickly or after a while; a few stay away very long, so the chance has a long tail."""
        room, came, when = place
        dt = max(0.0, t - when)
        quick = QUICK_OUT if room == OUTSIDE else 0.0 if came is None else 1 - MISSED if self.home.watched(room) else QUICK
        long_s = AWAY_S if room == OUTSIDE else STAY_S
        a, b = quick * math.exp(-dt / STEP_S), (1 - quick) * long_s / (long_s + dt)
        return a + b, a / STEP_S + b / (long_s + dt)

    def _wait(self, t):
        """Time passed. A story in which Ana has been somewhere unseen for five hours slowly loses against one in which the
        person walking about is Ana."""
        before, self.t = self.t, t if self.t is None else max(t, self.t)
        if before is None or self.t == before:
            return
        for s in self.stories:
            on = set(s.live.values())
            for label, place in s.at.items():
                if label not in on and place[0] is not None:
                    s.w += math.log(self._missing(place, self.t)[0] / self._missing(place, before)[0])
            for label in s.at:
                if is_visitor(label):
                    s.w += math.log(self._still_visiting(label, self.t) / self._still_visiting(label, before))
        self._keep(self.stories)

    def _still_visiting(self, label, t):
        return STAYS_OVER + (1 - STAYS_OVER) * math.exp(-max(0.0, t - self.came[label]) / VISIT_S)

    def _arrive(self, place, t, room, door):
        """Log of how likely somebody last known at `place`, and not seen since, appears in `room` this very second."""
        was, came, _ = place
        if was is None:
            return math.log(UNKNOWN_PER_S)
        left, falling = self._missing(place, t)
        cost, _, last = self.home.ways[(was, room)]
        if was == room:                                # they came in here from `came`, or were lost from view in here
            last = came
        elif came is None and self.home.watched(was):
            cost += math.log(MISSED)                   # lost from view there, and then nobody saw them leave
        return cost + self._door(door, last) + math.log(falling / left)

    @staticmethod
    def _door(door, last):
        return 0.0 if door == last else math.log(WRONG_DOOR if door else NO_DOOR)

    def _look(self, name, label):
        n = len(self.home.people)
        if label == EMPTY:
            return 0.01
        if is_visitor(label):
            return 1 - VISITOR_NAMED if name is None else VISITOR_NAMED / n
        if name is None:
            return LOOK_UNSURE
        wrong = LOOK_WRONG if n > 1 else 0.0
        return (1 - LOOK_UNSURE) * (1 - wrong if name == label else LOOK_WRONG / max(1, n - 1))

    def _looks(self, looks, label):
        """One vote for the whole visit, shared between all answers given."""
        said = [(name, much) for part in looks.values() for name, much in part.items()]
        total = sum(much for _, much in said)
        return sum(much / total * math.log(self._look(name, label)) for name, much in said) if total > 0 else 0.0

    def _keep(self, stories):
        """Join stories that agree about now (remembering how they differ about before), and give up the hopeless ones."""
        groups = {}
        for s in stories:
            groups.setdefault(s.key(), []).append(s)
        out = []
        for same in groups.values():
            first = same[0]
            if len(same) > 1:
                top = max(s.w for s in same)
                share = [math.exp(s.w - top) for s in same]
                total = sum(share)
                past = {}
                for piece in {p for s in same for p in s.past}:
                    past[piece] = mix = {}
                    for s, k in zip(same, share):
                        for label, c in s.past.get(piece, {}).items():
                            mix[label] = mix.get(label, 0.0) + c * k / total
                first = Story(top + math.log(total), first.live, first.at, past)
            out.append(first)
        out.sort(key=lambda s: -s.w)
        top = out[0].w
        self.stories = [s for s in out[:KEEP] if top - s.w <= DROP]
        for s in self.stories:
            s.w -= top
        if len(self.came) > 100:
            known = {label for s in self.stories for label in s.at}
            self.came = {label: t for label, t in self.came.items() if label in known}

    def _weights(self):
        total = sum(math.exp(s.w) for s in self.stories)
        return [(s, math.exp(s.w) / total) for s in self.stories]

    def _past(self, piece):
        out = {}
        for s, w in self._weights():
            for label, c in s.past[piece].items():
                label = "?" if is_visitor(label) else label
                out[label] = out.get(label, 0.0) + c * w
        return out
