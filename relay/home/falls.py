"""
FALLS_V1: what the camera and the radar each say about a possible fall, joined into one decision (docs/ONE_BOX.md).

Two rules come before everything else here:
  1. A sensor that is sure is enough. The other one is never needed for an alert and can never cancel it. Asking both to agree
     would lose every fall that one of them misses, and in a bathroom there is no camera at all.
  2. No news is not good news. "The camera does not see anybody" says nothing against a fall. Only seeing that same person
     upright again does, and only against a sensor that was unsure.

What two sensors add is the middle: a radar that only thinks it saw a fall becomes an alert when the camera thinks so too, or when
nobody has got up after a minute. Alone it would have to stay quiet or cry wolf.

THIS FILE SENDS NOTHING. It answers what should be sent. Live radar alerts stay off until the owner turns them on.
"""
SURE, MAYBE = "sure", "maybe"
TOGETHER_S = 30             # two doubtful reports this close together are about the same fall
NOT_UP_S = 60               # doubtful, and after this long nobody was seen upright
UPRIGHT_S = 5               # seen upright for this long: they are up
SAME_FALL_S = 45            # one fall, one alert (FALL_GAP_SEC in Server.py is the same)


class Case:
    def __init__(self, key, room, t):
        self.key, self.room, self.start, self.last = key, room, t, t
        self.said = {}                                 # sensor -> the strongest it said
        self.up_from, self.up_last, self.alerted, self.closed = None, None, False, False


class Judge:
    """One for the home. `who` is any key for one followed person (or None when a sensor does not know whom it means)."""
    def __init__(self):
        self.cases = []

    def report(self, t, room, sensor, strength, who=None):
        """A sensor reports a fall. Returns what to do: [{"do": "alert"|"confirmed", ...}]."""
        if strength not in (SURE, MAYBE):
            raise ValueError("strength is sure or maybe")
        c = self._case(t, room, who)
        if c is None:
            c = Case(who, room, t)
            self.cases.append(c)
        elif c.key is None:
            c.key = who
        news = sensor not in c.said
        if c.said.get(sensor) != SURE:
            c.said[sensor] = strength
        c.last = max(c.last, t)
        c.up_from = c.up_last = None
        if c.alerted:
            return [self._say("confirmed", c, t, "both saw it")] if news and len(c.said) > 1 else []
        if strength == SURE:
            return self._alert(c, t, "%s was sure" % sensor)
        if len(c.said) > 1:
            return self._alert(c, t, "camera and radar both thought so")
        return []

    def upright(self, t, room, who=None):
        """Somebody is clearly standing or walking, as seen by any sensor. It counts only for the person the report was about:
        a helper who walks in must not make the fall go away."""
        for c in self.cases:
            if c.room != room or c.closed or c.key is None or c.key != who or t < c.last:
                continue
            if c.up_from is None or t - c.up_last > 2:
                c.up_from = t
            c.up_last = t

    def tick(self, t):
        """Call every second. Doubtful reports nobody got up from become alerts here."""
        out = []
        for c in self.cases:
            up = c.up_from is not None and c.up_last - c.up_from >= UPRIGHT_S
            if not c.closed and not c.alerted:
                if up:
                    c.closed = True
                elif t - c.start >= NOT_UP_S:
                    out += self._alert(c, t, "%s thought so, and nobody got up for %d s" % (" and ".join(sorted(c.said)), NOT_UP_S))
            if c.alerted and not c.closed and up:
                c.closed = True
                out.append(self._say("got_up", c, t, "seen upright again"))
        self.cases = [c for c in self.cases if t - c.last < 3600 and not (c.closed and t - c.last > SAME_FALL_S)]
        return out

    def _case(self, t, room, who):
        same = [c for c in self.cases if c.room == room and not (c.closed and c.up_last is not None and t > c.up_last)
                and (who is None or c.key is None or c.key == who) and t - c.last <= (SAME_FALL_S if c.alerted else max(TOGETHER_S, NOT_UP_S))]
        return same[-1] if same else None

    def _alert(self, c, t, why):
        c.alerted = True
        return [self._say("alert", c, t, why)]

    @staticmethod
    def _say(do, c, t, why):
        return {"do": do, "t": t, "room": c.room, "who": c.key, "since": c.start, "sensors": sorted(c.said), "why": why}
