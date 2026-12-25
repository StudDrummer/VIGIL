"""CAMERA_SPOT_V1: while someone is putting up a camera, say whether the spot is good and, if not, what to change.

Runs inside the camera program, only while the app's "Find a good spot" screen is open (the server touches
WANT). It never changes fall detection. It looks at the picture itself (dark, blurred, covered, glare, still
moving) and at the body points of whoever walks through the room (is the whole body in the picture, how big,
is the camera crooked, how much of the room was walked). Moving the camera starts the walk again.

All words shown to families are written here, so they can be improved without a new app version.
What it cannot judge from a picture it does not claim: the mounting height is an instruction in the app.
"""
import json
import os
import time

import cv2
import numpy as np

WANT = "/dev/shm/vigil_spot_want"
RESET = "/dev/shm/vigil_spot_reset"
OUT = "/dev/shm/vigil_spot.json"

EVERY_S = 0.25          # body points are looked at 4 times a second
KEEP_S = 60.0           # only the last minute counts, so a fixed problem disappears
ENOUGH = 32             # about 8 seconds of someone on their feet
FAR = 0.22              # a standing person smaller than this part of the picture's height is too small
NEAR = 0.92
CROOKED = 9.0           # degrees
LEG = 1.37              # hip to ankle, in shoulder-to-hip lengths (median of 8,492 real standing poses)
SURE = 0.45


class SpotWatch:
    def __init__(self):
        self.reset()

    def reset(self):
        self.seen = []            # (t, dict) one per look at an upright person
        self.anchor = None
        self.off = 0
        self.moved_t = 0.0
        self.last = 0.0
        self.last_frame = 0.0
        self.gaps = []
        self.pic = {}
        self.people = 0
        self.person_t = 0.0
        self.passed = False       # SPOT_PACE_V1: found good; stays so until the camera moves or a problem appears
        self.pace = 0.25          # seconds between looks: a busy cloud camera manages one a second or less
        self.odd = []             # someone is there, but too little of them to judge

    # -- the picture --------------------------------------------------------
    def _picture(self, frame, now, close=False, anyone=False):
        g = cv2.cvtColor(cv2.resize(frame, (320, 180), interpolation=cv2.INTER_AREA), cv2.COLOR_BGR2GRAY)
        full = cv2.cvtColor(cv2.resize(frame, (640, 360), interpolation=cv2.INTER_AREA), cv2.COLOR_BGR2GRAY)
        b, gr, r = cv2.split(cv2.resize(frame, (64, 36), interpolation=cv2.INTER_AREA).astype(np.int16))
        self.pic = {"light": float(g.mean()), "spread": float(g.std()),
                    # detail against contrast, so a plain wall is not called blurred
                    "sharp": float(cv2.Laplacian(full, cv2.CV_32F, ksize=3).std() / max(6.0, float(full.std()))),
                    "glare": float((g > 250).mean()),
                    "night": bool(np.abs(b - gr).mean() + np.abs(gr - r).mean() < 3.0)}
        e = self._edges(g)
        if self.anchor is None:
            self.anchor = e
            return
        if close:                            # a person filling the picture hides the room, which is not a moved camera
            self.off = 0
            return
        same, n = 0, 0
        for r in range(4):
            for q in range(6):
                a = self.anchor[r * 45:r * 45 + 45, q * 53:q * 53 + 53].ravel()
                if a.std() < 4:
                    continue                     # plain wall: says nothing
                n += 1
                b2 = e[r * 45:r * 45 + 45, q * 53:q * 53 + 53].ravel()
                same += b2.std() > 1 and np.corrcoef(a, b2)[0, 1] > 0.5
        # 956 looks at a still camera with someone moving about: never under 0.52; moved ones mostly under 0.4
        self.off = self.off + 1 if n >= 4 and same < (0.35 if anyone else 0.5) * n else 0
        if self.off >= 2:
            self.anchor, self.off, self.moved_t, self.seen, self.odd, self.passed = e, 0, now, [], [], False

    @staticmethod
    def _edges(g):
        a = cv2.GaussianBlur(g, (0, 0), 1.5).astype(np.float32)
        return cv2.magnitude(cv2.Sobel(a, cv2.CV_32F, 1, 0), cv2.Sobel(a, cv2.CV_32F, 0, 1))

    # -- one person ---------------------------------------------------------
    @staticmethod
    def _look(k, w, h):
        """What one set of body points says. None = not someone upright."""
        k = np.asarray(k, dtype=np.float32)
        c = k[:, 2]
        if min(c[5], c[6], c[11], c[12]) < SURE:
            legs = min(c[11], c[12]) >= SURE and max(c[13], c[14]) >= SURE
            if legs and max(c[5], c[6]) < SURE and k[11:13, 1].min() < 0.45 * h:
                hp, kn = k[11:13, 1].mean(), max(k[i, 1] for i in (13, 14) if c[i] >= SURE)
                if kn - hp > 0.08 * h:                     # legs going down from a body that is above the picture
                    an = [i for i in (15, 16) if c[i] >= SURE and k[i, 1] < h - 3]
                    return {"tall": 1.0, "x": float(k[11:13, 0].mean()) / w, "foot": 1.0, "lean": 0.0, "wide": 0.0, "half": True,
                            "feet_ok": bool(an), "feet_cut": not an, "head_cut": True}
            return None
        sh, hp = (k[5, :2] + k[6, :2]) / 2, (k[11, :2] + k[12, :2]) / 2
        t = hp - sh
        torso = float(np.hypot(*t))
        if torso < 8 or t[1] < 0.8 * torso:
            return None
        knees = [k[i, :2] for i in (13, 14) if c[i] >= SURE]
        if knees and np.mean([q[1] for q in knees]) - hp[1] < 0.42 * torso:
            return None                                    # sitting
        ankles = [k[i, :2] for i in (15, 16) if c[i] >= SURE and k[i, 1] < h - 3]
        foot_y = float(max(q[1] for q in ankles)) if ankles else float(hp[1] + LEG * torso)
        head = float(k[0, 1]) if c[0] >= SURE else float(sh[1] - 0.45 * torso)
        return {"tall": (foot_y - head) * 1.08 / h, "x": float(hp[0]) / w, "foot": foot_y / h,
                "lean": float(np.degrees(np.arctan2(t[0], t[1]))),
                "feet_ok": bool(ankles), "feet_cut": not ankles and foot_y >= h * 0.97,
                "head_cut": float(sh[1] - 0.75 * torso) < 0, "half": False,
                "wide": float(abs(k[5, 0] - k[6, 0])) / torso}

    def update(self, frame, people, now=None):
        """people: list of 17x3 body points."""
        now = time.time() if now is None else now
        if self.last_frame and now - self.last_frame > 3.0:
            self.gaps.append(now)
        self.last_frame = now
        if now - self.last < EVERY_S:
            return
        if self.last:
            self.pace += 0.1 * (min(3.0, now - self.last) - self.pace)
        self.last = now
        h, w = frame.shape[:2]
        cover = 0.0
        for k in people:
            q = np.asarray(k)
            q = q[q[:, 2] >= 0.3]
            if len(q) > 3:
                cover = max(cover, float(np.ptp(q[:, 0]) * 1.5 * np.ptp(q[:, 1])) / (w * h))
        self._picture(frame, now, cover > 0.25, bool(people))
        self.people = len(people)
        if people:
            self.person_t = now
            big = max(people, key=lambda k: float(np.ptp(np.asarray(k)[:, 1])))
            r = self._look(big, w, h)
            if r and now - self.moved_t > 1.5:
                self.seen.append((now, r))
            elif now - self.moved_t > 1.5:
                self.odd.append(now)
        self.seen = [q for q in self.seen if now - q[0] <= KEEP_S]
        self.gaps = [q for q in self.gaps if now - q <= KEEP_S]
        self.odd = [q for q in self.odd if now - q <= KEEP_S]

    # -- what to say --------------------------------------------------------
    def verdict(self, now=None):
        now = time.time() if now is None else now
        p, S = self.pic, [q[1] for q in self.seen]
        n = len(S)
        part = lambda key: sum(1 for q in S if q[key]) / float(n) if n else 0.0
        whole = [q for q in S if not q["half"]]
        med = lambda key: float(np.median([q[key] for q in whole])) if whole else 0.5
        checks = []

        def check(cid, title, ok, fix="", detail=""):
            checks.append({"id": cid, "title": title, "ok": ok, "fix": fix if ok is False else "", "detail": detail if ok is False else ""})

        if not p:
            return {"state": "wait", "headline": "Waiting for the camera's picture", "detail": "This can take a few seconds.",
                    "checks": [], "progress": 0.0, "night": False}
        moving = now - self.moved_t < 1.5
        # the picture
        if p["light"] < 28:
            check("picture", "Clear picture", False, "Turn on a light", "The picture is too dark to judge this spot. If the room is already light, check that nothing covers the lens.")
        elif p["spread"] < 7:
            check("picture", "Clear picture", False, "Something may be covering the camera", "The picture is almost one single colour. Check that nothing is in front of the lens.")
        elif p["sharp"] < 0.16:
            check("picture", "Clear picture", False, "Wipe the lens", "The picture is blurred. Wipe the lens with a soft cloth and check that nothing is right in front of it.")
        elif p["glare"] > 0.18:
            check("picture", "Clear picture", False, "Turn the camera away from the window", "Bright light is shining into the camera, which hides people standing in front of it.")
        else:
            check("picture", "Clear picture", True)
        if len(self.gaps) >= 2:
            check("steady", "Picture keeps coming", False, "Move the camera closer to the Wi-Fi router", "The picture has stopped several times in the last minute.")
        else:
            check("steady", "Picture keeps coming", True)
        # the person
        some = n >= 10
        if not some:
            if len(self.odd) > 40 and n < 0.2 * len(self.odd):     # 10 s of someone who never shows as standing
                check("body", "Head to feet in the picture", False, "Stand up and walk, or move the camera further back",
                      "VIGIL can see someone, but not enough of them. It needs to see a whole person standing.")
            else:
                check("body", "Head to feet in the picture", None)
            check("size", "The right distance", None)
            check("level", "Camera is level", None)
        else:
            cut, hid, top = part("feet_cut"), 1 - part("feet_ok") - part("feet_cut"), part("head_cut")
            if cut > 0.35 and top > 0.35:
                check("body", "Head to feet in the picture", False, "Move the camera further back", "The person does not fit in the picture. Put the camera further away, such as in a corner of the room.")
            elif cut > 0.35:
                check("body", "Head to feet in the picture", False, "Tilt the camera down a little", "Feet are below the edge of the picture, so someone on the floor could be missed.")
            elif top > 0.35:
                check("body", "Head to feet in the picture", False, "Tilt the camera up a little", "Heads are above the edge of the picture.")
            elif hid > 0.45:
                check("body", "Head to feet in the picture", False, "Put the camera higher, or on another side of the room", "Furniture is hiding legs and the floor, so someone who falls there could be missed.")
            else:
                check("body", "Head to feet in the picture", True)
            tall = med("tall")
            if tall < FAR:
                check("size", "The right distance", False, "Move the camera closer", "People look too small from here to see a fall clearly.")
            elif tall > NEAR and part("feet_ok") > 0.5:
                check("size", "The right distance", False, "Move the camera further back", "People almost fill the picture, so they leave it easily.")
            else:
                check("size", "The right distance", True)
            mid = [q["lean"] for q in whole if 0.2 < q["x"] < 0.8]
            lean = float(np.median(mid)) if len(mid) >= 8 else 0.0
            if abs(lean) > CROOKED:
                check("level", "Camera is level", False, "Turn the camera level", "The room looks tilted to one side in the picture.")
            else:
                check("level", "Camera is level", True)
        # the walk
        xs, ta = [q["x"] for q in S], [q["tall"] for q in S]
        walked = 0.0
        if n >= 6:
            across = float(np.percentile(xs, 95) - np.percentile(xs, 5)) / 0.35
            deep = (float(np.percentile(ta, 95) / max(0.05, np.percentile(ta, 5))) - 1) / 0.35
            walked = min(1.0, max(across, deep))
        enough = float(max(12, min(ENOUGH, int(8.0 / self.pace))))      # about 8 seconds of them, at least 12 looks
        prog = min(1.0, 0.5 * min(1.0, n / enough) + 0.5 * walked)
        done = n >= enough and walked >= 0.999
        if done and not any(c["ok"] is False for c in checks):
            self.passed = True
        elif any(c["ok"] is False and c["id"] in ("body", "size", "level") for c in checks):
            self.passed = False                  # what a later walk showed counts more
        elif self.passed and not any(c["ok"] is False for c in checks):
            done, prog = True, 1.0
            for c in checks:
                c["ok"] = True
        check("walk", "Someone walked through the room", True if done else None)

        out = {"checks": checks, "progress": round(prog, 2), "night": bool(p["night"]), "people": self.people}
        bad = [c for c in checks if c["ok"] is False]
        if moving:
            out.update(state="moving", headline="The camera is moving", detail="Put it where you want it and let go. The check starts again by itself.")
        elif bad:
            out.update(state="fix", headline=bad[0]["fix"], detail=bad[0]["detail"])
        elif done:
            out.update(state="good", headline="This is a good spot", detail="VIGIL can see people from head to feet here. Fix the camera in place so it cannot turn.")
        elif not n and now - self.person_t > 3:
            out.update(state="walk", headline="Now walk through the room", detail="Go to the far side and back, on your feet, so VIGIL can check it sees all of you.")
        elif self.people > 1:
            out.update(state="walk", headline="Keep walking", detail="One person at a time works best.")
        else:
            out.update(state="walk", headline="Keep walking", detail="Go where the person usually is, then to the far side and back.")
        return out


_W = {"watch": None, "chk": 0.0, "on": False, "wrote": 0.0, "reset": 0.0}


def _mtime(p):
    try:
        return os.stat(p).st_mtime
    except OSError:
        return 0.0


def tick(frame, results, now=None):
    """Called for every analysed frame. Costs one file check a second when nobody is setting up."""
    now = time.time() if now is None else now
    if now - _W["chk"] > 1.0:
        _W["chk"] = now
        _W["on"] = now - _mtime(WANT) < 8
        r = _mtime(RESET)
        if r != _W["reset"]:
            _W["reset"], _W["watch"] = r, None
    if not _W["on"]:
        _W["watch"] = None
        return
    if _W["watch"] is None:
        _W["watch"] = SpotWatch()
    people = []
    if len(results) > 0 and getattr(results[0], "keypoints", None) is not None:
        d = results[0].keypoints.data
        people = list(d.cpu().numpy() if hasattr(d, "cpu") else np.asarray(d))
    _W["watch"].update(frame, people, now)
    if now - _W["wrote"] > 0.4:
        _W["wrote"] = now
        out = dict(_W["watch"].verdict(now), at=round(now, 2))
        with open(OUT + ".tmp", "w") as f:
            json.dump(out, f)
        os.replace(OUT + ".tmp", OUT)
