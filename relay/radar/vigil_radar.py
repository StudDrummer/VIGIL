#!/usr/bin/env python3
"""
RADAR_V1: the DFRobot C1001 (SEN0623) 60 GHz fall radar on a VIGIL box (Raspberry Pi 3).

    sudo python3 vigil_radar.py check                 is it wired, set up and answering?
    sudo python3 vigil_radar.py check --loopback      test the Pi's own pins (one wire from pin 8 to pin 10)
    sudo python3 vigil_radar.py watch                 show what it sees, live
    sudo python3 vigil_radar.py test --place upstairs-bath --water off --height 244
    sudo python3 vigil_radar.py report                every test so far, in one table
    sudo python3 vigil_radar.py live --height 244     report real falls to VIGIL (after the tests)

Add --sim to any of them to rehearse with a pretend sensor. Pretend results go in their own
folder and every table of them says SIMULATED.

Only Python's standard library is used. A test never sends an alert to anyone: only "live" does.
Every reading and every trial is written to the card as it happens, so a lost Wi-Fi connection
or a pulled plug loses at most the trial in progress; the same command carries on from there.

HEIGHTS_V1: besides "fall / no fall" the radar can say how high up it sees movement, in four bands of half a
meter. Every test saves that twice a second (series.jsonl), so each drop can be drawn, and "report" also makes
charts.html, summary.json and roommap.txt.

Wire format (from DFRobot's MIT-licensed DFRobot_HumanDetection library; the height report is from the manual of
the MicRadar R60AFD1 module, whose messages the C1001's match):
    53 59 | control | command | length (2) | data | sum of all bytes before | 54 43
An answer to a question has the question's command (0x80 set). The radar also reports changes
by itself with the same command without 0x80.
"""
import argparse
import csv
import fcntl
import glob
import json
import math
import os
import re
import select
import signal
import statistics
import struct
import sys
import termios
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
HEAD, TAIL = b"\x53\x59", b"\x54\x43"
MAX_DATA = 64
START_S = float(os.environ.get("VIGIL_RADAR_START_S", "10"))     # it needs 10 s after power-up, a mode change or a restart
# SLOW_SETTINGS_V1 (2026-12-28, first real C1001, firmware SFD1.JQ-01.00.04): written back to back and restarted at once, it answered
# every setting and then forgot them. It needs a pause between them and time to save before its restart.
GAP_S, SAVE_S = START_S * 0.15, START_S
FALL_MODE = 1
TICK_S = 0.5
POLL_S = 0.25                                                     # one question at a time, four a second

# (control, command) of every question asked
Q = {"mode": (0x02, 0xA8), "present": (0x80, 0x81), "motion": (0x80, 0x82), "move": (0x80, 0x83),
     "fall": (0x83, 0x81), "still_too_long": (0x83, 0x85), "height_cm": (0x06, 0x82), "fall_s": (0x83, 0x8C),
     "sensitivity": (0x83, 0x8D), "still_s": (0x83, 0x8A), "break_height_cm": (0x83, 0x91), "empty_s": (0x80, 0x92)}
Q_EXTRA = {"heights": (0x83, 0x8E), "track": (0x83, 0x92), "measured_height_cm": (0x83, 0x90)}
NAMES = {(c, k & 0x7F): n for n, (c, k) in dict(Q, **Q_EXTRA).items()}
STATES = ("present", "motion", "move", "fall", "still_too_long")
ROTATION = ("fall", "present", "fall", "motion", "fall", "move", "fall", "still_too_long")
ROTATION_EXTRA = ("fall", "heights", "present", "fall", "heights", "motion", "fall", "heights", "move", "fall", "heights", "still_too_long")
# setting -> (control, command, bytes): written only when the radar does not already have the value
SET = {"height_cm": (0x06, 0x02, 2), "fall_s": (0x83, 0x0C, 4), "sensitivity": (0x83, 0x0D, 1),
       "still_s": (0x83, 0x0A, 4), "empty_s": (0x80, 0x12, 4)}
# The same radar takes these two but had forgotten them after its restart. Neither decides whether a fall is reported ("still too
# long" and "nobody here" are separate messages), so for them it is enough that the radar says it has the value now; they are
# written again at every start. Height, fall time and sensitivity must survive the restart, or it is an error.
HELD_OK = ("still_s", "empty_s")
# switched on when the radar offers them; never required: a radar without them still does everything else
EXTRA_ON = {"heights": ((0x83, 0x15), (0x83, 0x95)), "track": ((0x83, 0x14), (0x83, 0x94))}
DEFAULTS = {"height_cm": 244, "fall_s": 5, "sensitivity": 3, "still_s": 200, "empty_s": 1}   # DFRobot's fall example, 8 ft ceiling


class RadarError(Exception):
    """A problem a person can fix; the text says how."""


# ------------------------------------------------------------------ the wire
def frame(ctrl, cmd, data=b"\x0f"):
    body = HEAD + bytes([ctrl, cmd]) + struct.pack(">H", len(data)) + bytes(data)
    return body + bytes([sum(body) & 0xFF]) + TAIL


class Parser:
    """Bytes in, whole checked frames out. After noise it looks again from the very next byte, so one
    damaged frame never takes the good one behind it with it."""
    def __init__(self):
        self.buf, self.bad, self.bytes_in = bytearray(), 0, 0

    def feed(self, data):
        self.buf += data
        self.bytes_in += len(data)
        out = []
        while True:
            i = self.buf.find(HEAD)
            if i < 0:
                del self.buf[:max(0, len(self.buf) - (1 if self.buf[-1:] == HEAD[:1] else 0))]
                return out
            del self.buf[:i]
            if len(self.buf) < 6:
                return out
            n = (self.buf[4] << 8) | self.buf[5]
            if n > MAX_DATA:
                self.bad += 1
                del self.buf[:1]
                continue
            if len(self.buf) < n + 9:
                return out
            f = bytes(self.buf[:n + 9])
            if f[n + 6] == sum(f[:n + 6]) & 0xFF and f[n + 7:] == TAIL:
                out.append((f[2], f[3], f[6:6 + n]))
                del self.buf[:n + 9]
            else:
                self.bad += 1
                del self.buf[:1]


def number(data):
    return int.from_bytes(data, "big") if data else None


def find_port():
    """The Pi pins 8 and 10. With Bluetooth off (radar_setup.sh) that is ttyAMA0; serial0 always points at it.
    Never ttyAMA0 by name: on a Pi 3 with Bluetooth on, that is the Bluetooth chip."""
    if os.environ.get("VIGIL_RADAR_PORT"):
        return os.environ["VIGIL_RADAR_PORT"]
    if os.path.exists("/dev/serial0"):
        return "/dev/serial0"
    raise RadarError("The Pi's serial pins are off. Run:  sudo bash %s/radar_setup.sh   then let the box restart." % HERE)


class Port:
    def __init__(self, path):
        try:
            self.fd = os.open(path, os.O_RDWR | os.O_NOCTTY | os.O_NONBLOCK)
        except PermissionError:
            raise RadarError("No permission to use %s. Put sudo in front of the command." % path)
        except OSError as e:
            raise RadarError("Cannot open %s (%s). Run radar_setup.sh, then restart the box." % (path, e.strerror))
        try:
            fcntl.flock(self.fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            os.close(self.fd)
            raise RadarError("Another program is using the radar. If VIGIL's live radar is on, stop it first:  "
                             "sudo systemctl stop vigil-radar")
        a = termios.tcgetattr(self.fd)
        a[0], a[1], a[3] = 0, 0, 0                                               # raw: nothing translated or echoed
        a[2] = termios.CS8 | termios.CREAD | termios.CLOCAL                      # 8N1, no flow control
        a[4] = a[5] = termios.B115200
        a[6][termios.VMIN], a[6][termios.VTIME] = 0, 0
        termios.tcsetattr(self.fd, termios.TCSANOW, a)
        termios.tcflush(self.fd, termios.TCIOFLUSH)

    def read(self, timeout):
        try:
            if not select.select([self.fd], [], [], max(0.0, timeout))[0]:
                return b""
            return os.read(self.fd, 512)
        except BlockingIOError:
            return b""
        except OSError as e:
            raise RadarError("The serial connection failed (%s)." % e.strerror)

    def write(self, data):
        end = time.monotonic() + 1.0
        while data:
            try:
                data = data[os.write(self.fd, data):]
            except BlockingIOError:
                if time.monotonic() > end:
                    raise RadarError("The serial connection is stuck.")
                select.select([], [self.fd], [], 0.1)
            except OSError as e:
                raise RadarError("The serial connection failed (%s)." % e.strerror)

    def close(self):
        try:
            os.close(self.fd)
        except OSError:
            pass


class Radar:
    def __init__(self, port, on_change=None):
        self.port, self.parser = port, Parser()
        self.state = {}                                # name -> last value
        self.on_change = on_change                     # (name, old, new, monotonic time)
        self.last_frame = None                         # monotonic time of the last good frame
        self.heard = {}                                # name -> monotonic time last heard
        self._turn, self._next = 0, 0.0
        self.want, self.held = {}, []                  # our settings; those it has now but forgets at a restart
        self.extras = {}                               # what it offers beyond fall / no fall
        self.on_tick, self._tick = None, 0.0           # called twice a second while listening

    def pump(self, timeout):
        """Read whatever arrives within timeout. Returns the frames."""
        frames = self.parser.feed(self.port.read(timeout))
        now = time.monotonic()
        for ctrl, cmd, data in frames:
            self.last_frame = now
            name = NAMES.get((ctrl, cmd & 0x7F))
            # an echo of our own question (a swapped or shorted wire) is not an answer
            if not name or not data or (cmd & 0x80 and data == b"\x0f" and name in ("fall", "present", "motion", "still_too_long")):
                continue
            if name in ("heights", "track"):
                self._extra(data, now)
                continue
            v = number(data)
            if name in ("fall", "present", "still_too_long") and v not in (0, 1) or name == "motion" and v not in (0, 1, 2):
                continue
            old = self.state.get(name)
            self.state[name], self.heard[name] = v, now
            if v != old and self.on_change:
                self.on_change(name, old, v, now)
        return frames

    def _extra(self, data, now):
        """Told apart by length: 6 bytes are heights (how many points, then the share in 0-0.5, 0.5-1, 1-1.5 and
        1.5-2 m), 4 bytes a position. DFRobot's own library reads the first two height numbers as x and y."""
        if len(data) == 6:
            bands = tuple(data[2:6])
            if sum(bands) > 110:                       # shares of 100: anything else is damaged
                return
            self.state["heights"], self.heard["heights"] = (data[0] << 8 | data[1],) + bands, now
        elif len(data) == 4:
            self.state["track"], self.heard["track"] = struct.unpack(">hh", data), now

    def switch_extras(self):
        """Turn on what it offers. Returns {"heights": True or False, "track": ...}."""
        new = False
        for name, ((c, on), (qc, q)) in EXTRA_ON.items():
            before = self.ask(qc, q, tries=2)
            if before is not None and before != b"\x01":
                self.ask(c, on, b"\x01", tries=2)
                new = new or self.ask(qc, q, tries=2) == b"\x01"
        if new:
            self.restart()
        for name, ((c, on), (qc, q)) in EXTRA_ON.items():
            now = self.ask(qc, q, tries=2)
            if new and now is not None and now != b"\x01":      # forgotten at the restart: on until the next one
                self.ask(c, on, b"\x01", tries=2)
                now = self.ask(qc, q, tries=2)
            self.extras[name] = now == b"\x01"
        if new and self.want:
            bad = self.hold()
            if bad:
                raise RadarError("The radar did not keep these settings: %s. Unplug the box for 10 seconds and try again." % ", ".join(bad))
        return self.extras

    def restart(self):
        """DFRobot: settings only count after a restart of the radar. First give it time to save them."""
        self.settle(SAVE_S)
        self.ask(0x01, 0x02)
        self.settle()

    def write(self, names):
        for k in names:
            ctrl, cmd, size = SET[k]
            self.ask(ctrl, cmd, int(self.want[k]).to_bytes(size, "big"))
            self.settle(GAP_S)

    def wrong(self):
        return [k for k in SET if self.get(k) != self.want[k]]

    def hold(self):
        """After a restart: writes again what it may forget. Returns the settings that are still not right."""
        lost = self.wrong()
        if lost and all(k in HELD_OK for k in lost):
            self.held = lost
            self.write(lost)
            lost = self.wrong()
        return lost

    def ask(self, ctrl, cmd, data=b"\x0f", tries=3, wait=1.0):
        """One question, the data of its answer, or None."""
        q = frame(ctrl, cmd, data)
        for _ in range(tries):
            self.port.write(q)
            end = time.monotonic() + wait
            while time.monotonic() < end:
                for c, k, d in self.pump(end - time.monotonic()):
                    if (c, k) == (ctrl, cmd) and not (cmd & 0x80 and d == data):   # our own question echoed is no answer
                        return d
        return None

    def get(self, name):
        d = self.ask(*Q[name])
        return number(d) if d is not None else None

    def settle(self, seconds=None):
        end = time.monotonic() + (START_S if seconds is None else seconds)
        while time.monotonic() < end:
            self.pump(min(0.5, end - time.monotonic()))

    def alive(self, patience=None):
        """Answers within patience seconds? (It says nothing for about 10 s after power-up.)"""
        end = time.monotonic() + (START_S + 5 if patience is None else patience)
        while True:
            if self.get("mode") is not None:
                return True
            if time.monotonic() >= end:
                return False

    def settings(self):
        return {n: self.get(n) for n in ("mode", "height_cm", "fall_s", "sensitivity", "still_s", "empty_s", "break_height_cm")}

    def configure(self, want, say=lambda m: None):
        """Fall mode and our settings, checked by reading them back. Writes only what differs."""
        want = self.want = dict(DEFAULTS, **{k: v for k, v in want.items() if v is not None})
        bad = []
        for attempt in range(3):
            if self.get("mode") != FALL_MODE:
                say("switching it to fall detection (%.0f seconds)" % START_S)
                self.port.write(frame(0x02, 0x08, bytes([FALL_MODE])))
                self.settle()
                if self.get("mode") != FALL_MODE:
                    continue
            wrong = self.wrong()
            if not wrong:
                return self.settings()
            say("saving its settings: %s" % ", ".join("%s=%s" % (k, want[k]) for k in wrong))
            self.write(wrong)
            self.restart()
            bad = self.hold()
            if not bad and self.get("mode") == FALL_MODE:
                return self.settings()
        if self.get("mode") != FALL_MODE:
            raise RadarError("The radar will not switch to fall detection. Unplug the box for 10 seconds and try again.")
        if bad:
            raise RadarError("The radar did not keep these settings: %s. Unplug the box for 10 seconds and try again." % ", ".join(bad))
        return self.settings()

    def step(self, timeout=0.05):
        """Call over and over: keeps the questions going and the answers coming."""
        now = time.monotonic()
        if now >= self._next:
            turns = ROTATION_EXTRA if self.extras.get("heights") else ROTATION
            name = turns[self._turn % len(turns)]
            self.port.write(frame(*(Q.get(name) or Q_EXTRA[name])))
            self._turn += 1
            # with the heights there is more to ask: a little faster, so the fall state is still asked twice a second
            self._next = now + POLL_S * (0.67 if turns is ROTATION_EXTRA else 1.0)
        self.pump(timeout)
        if self.on_tick and time.monotonic() - self._tick >= TICK_S:
            self._tick = time.monotonic()
            self.on_tick(self._tick)

    def quiet_s(self):
        """Seconds since the fall state was last heard (that is what matters, not just any byte)."""
        t = self.heard.get("fall")
        return float("inf") if t is None else time.monotonic() - t


def connect(args):
    """Open the port and wait for the radar, or say exactly what to look at."""
    r = Radar(Port(args.port or find_port()))
    if r.alive():
        return r
    n, bad = r.parser.bytes_in, r.parser.bad
    if n == 0:
        why = ("Nothing at all comes from the radar. Turn the box off, then check in this order: VIN on pin 2 (5 V), GND on pin 6, "
               "the radar's TX on pin 10 and its RX on pin 8 (TX and RX swapped is the usual mistake), and every solder joint.")
    elif r.last_frame:
        why = ("Our own questions come back but no answers: the radar's TX and RX touch each other or the same pin. "
               "Turn the box off and check pins 8 and 10.")
    else:
        why = ("Something arrives but it is garbled (%d bytes, %d damaged messages). Turn the box off and check GND on pin 6 and "
               "the solder joints on TX and RX; keep the wires away from the power cable." % (n, bad))
    r.port.close()
    raise RadarError(why)


# ------------------------------------------------------------------ files on the card
def results_dir(sim):
    base = os.environ.get("VIGIL_RADAR_DIR", os.path.join(HERE, "results"))
    return os.path.join(base, "SIMULATED") if sim else base


def give_back(path):
    """sudo makes the files root's; hand them to the person so they can be copied to the Mac."""
    uid, gid = os.environ.get("SUDO_UID"), os.environ.get("SUDO_GID")
    if uid and gid and os.geteuid() == 0:
        for root, dirs, files in os.walk(path):
            for f in [root] + [os.path.join(root, x) for x in files]:
                try:
                    os.chown(f, int(uid), int(gid))
                except OSError:
                    pass


def append(path, obj, sync=True):
    cut = False                                        # a pulled plug leaves half a line: the next one starts fresh
    try:
        with open(path, "rb") as f:
            f.seek(-1, os.SEEK_END)
            cut = f.read(1) != b"\n"
    except OSError:
        pass
    with open(path, "a") as f:
        f.write(("\n" if cut else "") + json.dumps(obj) + "\n")
        f.flush()
        if sync:
            os.fsync(f.fileno())


def read_lines(path):
    out = []
    try:
        with open(path) as f:
            for line in f:
                try:
                    out.append(json.loads(line))
                except ValueError:
                    pass                               # the half-written last line of a pulled plug
    except OSError:
        pass
    return out


def save_json(path, obj):
    with open(path + ".tmp", "w") as f:
        json.dump(obj, f, indent=1)
        f.flush()
        os.fsync(f.fileno())
    os.replace(path + ".tmp", path)


def stamp():
    return time.strftime("%Y-%m-%d %H:%M:%S")


def say(msg=""):
    """Print, and carry on if the Wi-Fi (and so the screen) went away."""
    try:
        print(msg, flush=True)
    except OSError:
        pass


class Gone(Exception):
    """The person's connection to the box ended."""


def ask_person(q):
    try:
        return input(q).strip()
    except (EOFError, OSError):
        raise Gone()


# ------------------------------------------------------------------ the test
MOVES = [
    "Walk in, walk around once, walk out",
    "Sit down on the closed toilet lid, wait 5 seconds, stand up",
    "Wash your hands at the sink",
    "Bend down and pick something up off the floor",
    "Crouch as if reaching into a low cupboard, then stand up",
    "Kneel or sit on the floor to tie a shoe, then stand up",
    "Drop a towel on the floor and pick it up",
    "Stand still for 20 seconds",
    "Walk in and out quickly, twice",
    "Reach up high, then bend down to the floor",
]
TEXT = {"empty": "EMPTY ROOM. Everyone leaves and the door stays as it will be in real use.",
        "move": "EVERYDAY MOVEMENT",
        "drop": "DUMMY DROP. Hold the dummy upright beside the mat, let go when it says NOW, then step back.",
        "mat": "MAT FALL by an adult volunteer. Dry room, thick mat, second person watching. Stay down 15 seconds.",
        "lie": "LYING DOWN ON PURPOSE. Slowly, onto the mat, and lie still until it says DONE. Not a fall, and counted on its own."}


# SHORT_TEST_V1, decided 2026-12-25 before any real data: the shower runs about as long as one shower. Everyday movements and
# drops keep the numbers ROOM_MAP_V1 needs (5 or more). A drop stops recording once the radar has found it; a missed one
# keeps its whole window, so a slow answer is never cut off and called a miss sooner than another.
SHORT = {"empty": {"off": 2, "on": 1}, "moves": 5, "drops": 8, "move_s": 20, "fall_window_s": 40, "after_s": 3,
         "count_s": 3, "leave_s": 20}
# the five that look most like a fall come first in the short test: sitting, bending, crouching, kneeling, a dropped towel
SHORT_MOVES = [1, 3, 4, 5, 6]

# CONFIRM_TEST_V1, fixed on 2026-12-28, after the first 8 falls and before any of these: does what the pilot suggested hold on NEW falls?
# One dry room, the pilot's height and settings, falls by a person only (nothing here is ever called a dummy). Every trial is recorded for
# the same 30 s, found or not, so falls and look-alikes get the same chances and it shows how long a still person stays visible.
# Fall and look-alike take turns in this order; the mat moves once, halfway. Three questions, answered by radar_charts.confirm():
#   1. the radar's own alarm: falls found of 10, look-alikes that set it off of 10
#   2. LOW_SHARE_V1, not changed: the same two counts, and the two alarms together
#   3. after a fall, when do fewer than 10 points remain?
# Lying down on purpose is reported on its own: on a bathroom floor it may deserve an alert, so it is neither a fall nor a mistake.
# The pilot's 8 falls suggested the rule, so they are never added to these.
CONFIRM = {"empty_min": 2, "seconds": 30, "count_s": 3, "leave_s": 20}
LOOKALIKES = {"sit": "Sit down on a chair, wait 5 seconds, stand up", "bend": "Bend down and pick something up off the floor",
              "crouch": "Crouch as if reaching into a low cupboard, then stand up",
              "kneel": "Kneel to tie a shoe, then stand up", "floor": "Sit down on the floor and stay sitting until it says DONE"}
CONFIRM_ORDER = (("under the radar", ("forward", "sit", "left", "floor", "bend", "right", "lie", "kneel", "forward", "crouch", "left")),
                 ("one big step to the side of the radar", ("kneel", "right", "bend", "forward", "floor", "lie", "left", "sit", "right", "crouch", "forward")))

# ROOM_STATES_V1, fixed on 2026-12-28 before any bathroom data: what does an EMPTY bathroom look like to this radar when it is quiet, with
# the fan, after a flush and with the shower? Then five ordinary movements in the same state. Nobody falls and no dummy is needed.
# The shower's part is its own run (--water on), so the water is on for about 7 minutes.
ROOM_STATES = {"off": (("quiet: fan off, no water", 150, None, "Fan off, all water off."), ("fan on", 150, None, "Turn the fan on. No water."),
                       ("toilet flushed", 60, 8, "Fan off. Flush, press Enter at once and leave.")),
               "on": (("shower on", 150, None, "Turn the shower on, cold or lukewarm (no steam). Fan off."),)}
ROOM_MOVES = (1, 2, 3, 4, 9)
ROOM = {"move_s": 20, "count_s": 5, "leave_s": 20}


def design_plan(args):
    plan = []
    if args.confirm:
        plan.append({"kind": "empty", "what": "empty room, quiet", "seconds": CONFIRM["empty_min"] * 60})
        for spot, order in CONFIRM_ORDER:
            for x in order:
                kind = x if x == "lie" else "move" if x in LOOKALIKES else "mat"
                what = {"lie": "lie down slowly on the mat", "move": LOOKALIKES.get(x), "mat": "a person, controlled fall on the mat, %s" % x}[kind]
                plan.append({"kind": kind, "what": what, "spot": spot, "seconds": CONFIRM["seconds"]})
    else:
        for what, secs, leave, do in ROOM_STATES[args.water]:
            plan.append({"kind": "empty", "what": what, "seconds": secs, "do": do, "leave": leave})
        plan += [{"kind": "move", "what": MOVES[i], "seconds": ROOM["move_s"]} for i in ROOM_MOVES]
    return plan


def make_plan(args):
    if design(args):
        return [dict(p, n=i + 1) for i, p in enumerate(design_plan(args))]
    plan = []
    if args.empty_min > 0:
        plan.append({"kind": "empty", "what": "empty room, water %s" % args.water, "seconds": args.empty_min * 60})
    order = SHORT_MOVES if args.quick else range(len(MOVES))
    plan += [{"kind": "move", "what": MOVES[order[i % len(order)]], "seconds": args.move_s} for i in range(args.moves)]
    plan += [{"kind": "drop", "what": "dummy dropped on the mat", "seconds": args.fall_window_s} for _ in range(args.drops)]
    plan += [{"kind": "mat", "what": "adult volunteer, controlled fall on the mat", "seconds": args.fall_window_s} for _ in range(args.mat_falls)]
    return [dict(p, n=i + 1) for i, p in enumerate(plan)]


def design(args):
    return "confirm" if args.confirm else "room" if args.room_check else ""


def slug(s):
    return re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-")[:40]


def open_session(args):
    """A new folder, or the unfinished one for this same room and water."""
    base = results_dir(args.sim)
    os.makedirs(base, exist_ok=True)
    tail = "_%s%s_water-%s" % (slug(args.place), "-pilot" if args.pilot else "-" + design(args) if design(args) else "", args.water)
    if not args.new:
        for d in sorted(glob.glob(os.path.join(base, "*" + tail + "*")), reverse=True):
            try:
                with open(os.path.join(d, "session.json")) as f:
                    s = json.load(f)
            except (OSError, ValueError):
                continue
            if s.get("done") or s["settings_wanted"]["height_cm"] != args.height or bool(s.get("quick")) != bool(args.quick) or s.get("design", "") != design(args):
                continue
            return d, s, True
    d0 = d = os.path.join(base, time.strftime("%Y-%m-%d_%H%M") + tail)
    k = 2
    while os.path.exists(d):
        d, k = "%s_%d" % (d0, k), k + 1
    os.makedirs(d)
    s = {"place": args.place + (" (pilot)" if args.pilot else " (%s)" % {"confirm": "new falls", "room": "empty room"}[design(args)] if design(args) else ""), "water": args.water, "started": stamp(), "simulated": bool(args.sim), "done": False,
         "quick": bool(args.quick), "design": design(args), "settings_wanted": {"height_cm": args.height, "fall_s": args.fall_s, "sensitivity": args.sensitivity},
         "plan": make_plan(args)}
    save_json(os.path.join(d, "session.json"), s)
    return d, s, False


class Recorder:
    """Every change goes to readings.jsonl; keeps the falls it saw for the trial in progress."""
    def __init__(self, radar, folder):
        self.path = os.path.join(folder, "readings.jsonl")
        self.series = os.path.join(folder, "series.jsonl")
        self.trial, self.falls, self.radar = None, [], radar
        self.attempt, self.t0 = None, 0.0
        radar.on_change, radar.on_tick = self.change, self.tick

    def begin(self, n, attempt):
        self.trial, self.attempt, self.t0 = n, attempt, time.monotonic()

    def tick(self, now):
        """HEIGHTS_V1: everything the radar says, twice a second. A value older than 3 s is written as unknown."""
        r = self.radar
        get = lambda k: r.state.get(k) if now - r.heard.get(k, -1e9) <= 3.0 else None
        # these three are asked rarely and sent by the radar on change: the last word stands while it answers
        keep = lambda k: r.state.get(k) if r.quiet_s() <= SILENT_S else None
        append(self.series, {"n": self.trial, "try": self.attempt, "s": round(now - self.t0, 2) if self.trial else None,
                             "fall": keep("fall"), "present": keep("present"), "motion": keep("motion"), "move": keep("move"),
                             "heights": get("heights"), "track": get("track")}, sync=False)

    def change(self, name, old, new, at):
        append(self.path, {"at": stamp(), "t": round(at, 3), "trial": self.trial, "what": name, "from": old, "to": new},
               sync=name == "fall")
        if name == "fall" and new == 1 and old == 0:
            self.falls.append(at)


SILENT_S = 5.0


def run_for(radar, seconds, tick=None, enough=None):
    """Listen for this long, or until enough() says so. Returns (seconds the radar was silent, share of the time it saw a person)."""
    t0 = last = time.monotonic()
    silent = seen = heard = 0.0
    told = False
    while True:
        now = time.monotonic()
        if now - t0 >= seconds or (enough and enough()):
            break
        radar.step()
        after = time.monotonic()
        if radar.quiet_s() > SILENT_S:
            silent += after - last
            if not told:
                told = True
                say("   The radar went quiet. Still trying...")
        else:
            told = False
            heard += after - last
            if radar.state.get("present") == 1:
                seen += after - last
        last = after
        if tick:
            tick(seconds - (after - t0))
    return silent, (seen / heard if heard else 0.0)


def wait_clear(radar, limit):
    """The next trial must start with the radar saying "no fall"."""
    end = time.monotonic() + limit
    told = False
    while radar.state.get("fall") != 0 or radar.quiet_s() > SILENT_S:
        radar.step()
        if not told and radar.state.get("fall") == 1:
            told = True
            say("   Waiting for the radar to clear the last fall (stand the dummy up or move it away)...")
        if time.monotonic() > end:
            return False
    return True


def one_trial(radar, rec, t, args, first_of_kind):
    say()
    say("Trial %d of %d   %s" % (t["n"], args.total, "FALL onto the thick mat, second person watching." if t.get("spot") and t["kind"] == "mat"
        else TEXT[t["kind"]] if first_of_kind or t["kind"] != "move" else TEXT["move"]))
    if t["kind"] == "move":
        say("   " + t["what"])
    if t.get("spot"):
        say("   Where: %s" % t["spot"])
        if t["kind"] == "mat":
            say("   Fall: from kneeling, %s. Lie still until it says DONE." % {"forward": "forward onto your hands"}.get(
                t["what"].split(", ")[-1], "to your " + t["what"].split(", ")[-1]))
    if t.get("do"):
        say("   " + t["do"])
    if t["kind"] == "empty":
        a = ask_person("   Press Enter, then leave. It records for %d minute%s by itself. " % (round(t["seconds"] / 60), "" if round(t["seconds"] / 60) == 1 else "s"))
    else:
        a = ask_person("   Press Enter when ready (q to stop for now). ")
    if a.lower() == "q":
        raise Gone()
    if not wait_clear(radar, args.clear_s):
        say("   It still reports the last fall after %d s. That is written down; carrying on." % args.clear_s)
        if radar.quiet_s() > SILENT_S:
            raise RadarError("The radar stopped answering. Check the wires, then run the same command: it carries on from this trial.")
    stuck = radar.state.get("fall") == 1
    count = (args.leave_s if t.get("leave") is None else min(args.leave_s, t["leave"])) if t["kind"] == "empty" else args.count_s
    for i in range(int(count), 0, -1):
        if t["kind"] != "empty" or i % 10 == 0 or i <= 3:
            say("   %d" % i)
        run_for(radar, 1.0)
    if t["kind"] != "empty":
        say("   NOW")
    before = len(rec.falls)
    t0 = time.monotonic()
    began = stamp()
    rec.begin(t["n"], began)
    ticks = {"next": 60}

    def tick(left):
        if t["kind"] == "empty" and t["seconds"] - left >= ticks["next"]:
            say("   %d min left" % round(left / 60))
            ticks["next"] += 60
    found = lambda: len(rec.falls) > before and time.monotonic() - rec.falls[before] >= SHORT["after_s"]
    silent, seen = run_for(radar, t["seconds"], tick, found if args.quick and t["kind"] in ("drop", "mat") else None)
    recorded = time.monotonic() - t0
    rec.trial = None
    if t.get("spot"):
        say("   DONE. Get up slowly.")
    hits = [f - t0 for f in rec.falls[before:]]
    out = {"n": t["n"], "kind": t["kind"], "what": t["what"], "at": began, "seconds": t["seconds"], "recorded_s": round(recorded, 1),
           "alarms": len(hits), "first_alarm_s": round(hits[0], 1) if hits else None,
           "person_seen": round(seen, 3), "radar_silent_s": round(silent, 1), "started_during_old_fall": stuck, "ok": True, "note": ""}
    if t.get("spot"):
        out["spot"] = t["spot"]
    if silent > max(5.0, 0.1 * t["seconds"]):
        out.update(ok=False, note="radar silent for %.0f s" % silent)
        say("   The radar was silent for part of this one, so it does not count. It will be done again.")
        return out
    # asked BEFORE the result is shown, so a bad result cannot be the reason for doing it again
    if t["kind"] != "empty":
        while True:
            a = ask_person("   Did you do it as planned? Enter = yes, or type what went wrong to do it again: ")
            if not a:
                break
            if a.lower() in ("y", "yes"):
                break
            out.update(ok=False, note=a[:200])
            break
    if out["ok"]:
        if t["kind"] in ("drop", "mat"):
            say("   Result: %s" % ("DETECTED after %.1f s" % hits[0] if hits else "MISSED"))
        elif t["kind"] == "lie":
            say("   Result: %s" % ("the radar called it a fall after %.1f s" % hits[0] if hits else "no alarm"))
        else:
            say("   Result: %s" % ("FALSE ALARM (%d)" % len(hits) if hits else "no false alarm"))
    else:
        say("   Written down with your note, and it will be done again.")
    return out


def cmd_test(args):
    if design(args):
        if args.quick or args.pilot or (args.confirm and args.room_check):
            raise RadarError("--confirm and --room-check are tests of their own. Leave out --quick and --pilot, and use one at a time.")
        if (args.fall_s, args.sensitivity) != (DEFAULTS["fall_s"], DEFAULTS["sensitivity"]):
            raise RadarError("This test keeps the pilot's settings, so that nothing but the falls is new. Leave out --fall-s and --sensitivity.")
        if args.confirm and args.water == "on":
            raise RadarError("Falls by a person are only for a dry room. Run them with --water off.")
        args.count_s, args.leave_s = ((CONFIRM if args.confirm else ROOM)[k] for k in ("count_s", "leave_s"))
        args.mat_falls = 0
    if args.quick:
        args.empty_min, args.moves, args.drops = SHORT["empty"][args.water], SHORT["moves"], SHORT["drops"]
        args.move_s, args.fall_window_s, args.count_s, args.leave_s = (SHORT[k] for k in ("move_s", "fall_window_s", "count_s", "leave_s"))
    if args.pilot:
        args.empty_min, args.moves, args.drops, args.mat_falls = min(args.empty_min, 1 if args.quick else 2), 4, 4, 4
    if args.mat_falls and args.water == "on":
        raise RadarError("Mat falls are only for a dry room. Run them with --water off.")
    folder, s, again = open_session(args)
    args.total = len(s["plan"])
    trials = os.path.join(folder, "trials.jsonl")
    done = {t["n"] for t in read_lines(trials) if t.get("ok")}
    radar = connect(args)
    keep = {"height_cm": args.height, "fall_s": args.fall_s, "sensitivity": args.sensitivity}
    got = radar.configure(keep, lambda m: say("  " + m))
    extras = radar.switch_extras()
    if again:
        say("Carrying on with %s: %d of %d done." % (os.path.basename(folder), len(done), args.total))
    else:
        s["settings"], s["held"], s["box"], s["extras"] = radar.settings() if extras else got, radar.held, box_facts(), extras
        save_json(os.path.join(folder, "session.json"), s)
        say("New test: %s, water %s, radar %d cm above the floor. %d trials." % (args.place, args.water, args.height, args.total))
    if args.sim:
        say("SIMULATED: this is a rehearsal with a pretend sensor. Never use these numbers.")
    say("No alert is sent to anyone during a test.")
    if args.confirm:
        say("SAFETY: dry room, thick mat, falls from kneeling only, and an adult watching the whole time. Stop if anything hurts.")
    if args.room_check:
        say("SAFETY: nobody falls in this one. The box and its plug stay away from the water; dry your hands before you touch anything.")
    elif args.water == "on":
        say("SAFETY: the mat and the dummy stay on dry floor, outside the shower. Wipe up any water before the next trial.")
    rec = Recorder(radar, folder)
    # a dropped Wi-Fi connection must not kill the trial in progress
    signal.signal(signal.SIGHUP, signal.SIG_IGN)
    kinds = set()
    try:
        for t in s["plan"]:
            while t["n"] not in done:
                r = one_trial(radar, rec, t, args, t["kind"] not in kinds)
                kinds.add(t["kind"])
                append(trials, r)
                if r["ok"]:
                    done.add(t["n"])
        s["done"] = True
        s["finished"] = stamp()
        save_json(os.path.join(folder, "session.json"), s)
        say("\nAll %d trials done." % args.total)
    except (Gone, KeyboardInterrupt):
        say("\nStopped after %d of %d. The same command carries on from there." % (len(done), args.total))
    finally:
        radar.port.close()
        write_report(args.sim)
        give_back(results_dir(args.sim))
    say(report_text(args.sim))
    say(design_text(args.sim))
    if args.pilot and s.get("done"):
        say("\n" + pilot_verdict([t for t in read_lines(trials) if t.get("ok")]))
    return 0


def pilot_verdict(trials):
    """PILOT_V1: can the dummy stand in for a person with THIS radar? Decided before the bathroom, not after."""
    hit = lambda k: (sum(1 for t in trials if t["kind"] == k and t["alarms"]), sum(1 for t in trials if t["kind"] == k))
    (d, dn), (m, mn) = hit("drop"), hit("mat")
    if not mn:
        return "NEXT: no adult mat falls were done, so nothing says whether a missed dummy means a missed person."
    if m * 4 >= mn * 3 and d * 4 >= dn * 3:
        return "NEXT: it finds the person and the dummy. Go on to the bathroom."
    if m * 4 >= mn * 3:
        return ("NEXT: it finds the person but often misses the dummy (%d of %d). A still dummy does not breathe, and this radar looks for people. "
                "Do not count dummy drops as detections. Write this down: it is a real finding. Send the results before using the bathroom." % (d, dn))
    return ("NEXT: it missed falls by a person (%d of %d found). Check that it lies flat, faces the floor and that the height is right, "
            "then run the pilot again with --new. DFRobot's own test was at 270 cm. Send the results before using the bathroom." % (m, mn))


# ------------------------------------------------------------------ the report
def wilson(k, n, z=1.96):
    """95% range for a share: honest with 10 trials, where 10 of 10 does not mean 100%."""
    if not n:
        return None
    p, d = k / n, 1 + z * z / n
    mid = (p + z * z / (2 * n)) / d
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return max(0.0, mid - half), min(1.0, mid + half)


BY_PERSON = "a person, controlled fall on the mat"


def cmd_relabel(args):
    """RELABEL_V1: a person did the falls the program calls dummy drops. A person counted as a dummy is a false statement in a
    report, so this says who fell. The recordings and the results are not touched, and the report says it was corrected."""
    path = os.path.join(results_dir(args.sim), os.path.basename(args.folder.rstrip("/")), "session.json")
    try:
        with open(path) as f:
            s = json.load(f)
    except (OSError, ValueError):
        raise RadarError("There is no test called %s in %s." % (args.folder, results_dir(args.sim)))
    s["by_person"] = {"why": args.why, "at": stamp()}
    save_json(path, s)
    return cmd_report(args)


def sessions(sim):
    out = []
    for d in sorted(glob.glob(os.path.join(results_dir(sim), "20*"))):
        try:
            with open(os.path.join(d, "session.json")) as f:
                s = json.load(f)
        except (OSError, ValueError):
            continue
        s["folder"], s["trials"] = os.path.basename(d), read_lines(os.path.join(d, "trials.jsonl"))
        if s.get("by_person"):                         # RELABEL_V1: only the reading changes; trials.jsonl stays as it was recorded
            s["trials"] = [dict(t, kind="mat", what=BY_PERSON, recorded_as="dummy drop") if t.get("kind") == "drop" else t for t in s["trials"]]
        out.append(s)
    return out


def summarize(sim):
    """One row per room, water, radar height and settings: different setups are never added together."""
    groups = {}
    for s in sessions(sim):
        w = s["settings_wanted"]
        groups.setdefault((s["place"], s["water"], w["height_cm"], w["fall_s"], w["sensitivity"]), []).append(s)
    rows = []
    for (place, water, h, fs, sens), ss in sorted(groups.items()):
        ts = [t for s in ss for t in s["trials"]]
        good = [t for t in ts if t.get("ok")]
        k = lambda kind: [t for t in good if t["kind"] == kind]
        row = {"place": place, "water": water, "height_cm": h, "fall_s": fs, "sensitivity": sens,
               "corrected": [s["by_person"]["why"] for s in ss if s.get("by_person")], "sessions": len(ss), "finished": all(s.get("done") for s in ss), "redone": len(ts) - len(good)}
        for kind in ("drop", "mat"):
            hit = [t for t in k(kind) if t["alarms"]]
            row[kind + "s"], row[kind + "s_detected"] = len(k(kind)), len(hit)
            row[kind + "_range"] = wilson(len(hit), len(k(kind)))
            row[kind + "_median_s"] = round(statistics.median(t["first_alarm_s"] for t in hit), 1) if hit else None
        bad = [t for t in k("move") if t["alarms"]]
        row.update(moves=len(k("move")), moves_false=len(bad), move_range=wilson(len(bad), len(k("move"))),
                   moves_named=[t["what"] for t in bad])
        secs = sum(t["seconds"] for t in k("empty"))
        row["during_old_fall"] = sum(1 for t in k("drop") + k("mat") if t.get("started_during_old_fall"))
        row.update(empty_min=round(secs / 60, 1), empty_alarms=sum(t["alarms"] for t in k("empty")),
                   empty_person=round(sum(t["person_seen"] * t["seconds"] for t in k("empty")) / secs, 3) if secs else None)
        rows.append(row)
    return rows


def share(k, n, r):
    return "none yet" if not n else "%d of %d (%.0f%%, range %.0f-%.0f%%)" % (k, n, 100 * k / n, 100 * r[0], 100 * r[1])


def report_text(sim):
    rows = summarize(sim)
    if not rows:
        return "No tests yet."
    out = ["", "SIMULATED: a rehearsal with a pretend sensor. NOT REAL DATA." if sim else "Radar tests so far"]
    for r in rows:
        out += ["", "%s, water %s   (radar at %d cm, waits %d s, sensitivity %d)%s" % (
            r["place"], r["water"], r["height_cm"], r["fall_s"], r["sensitivity"], "" if r["finished"] else "   NOT FINISHED")]
        if r["drops"] or not r["mats"]:
            out.append("  Dummy drops detected     " + share(r["drops_detected"], r["drops"], r["drop_range"]) +
                   (", after %.1f s (middle value)" % r["drop_median_s"] if r["drop_median_s"] is not None else ""))
        if r["mats"]:
            out.append("  Falls by a person, found " + share(r["mats_detected"], r["mats"], r["mat_range"]) +
                       (", after %.1f s (middle value)" % r["mat_median_s"] if r["mat_median_s"] is not None else ""))
        out.append("  Movements with a false alarm  " + share(r["moves_false"], r["moves"], r["move_range"]))
        out += ["      - " + m for m in r["moves_named"]]
        if r["empty_min"]:
            out.append("  Empty room               %d false alarm%s in %g min; saw a person %.0f%% of the time" % (
                r["empty_alarms"], "" if r["empty_alarms"] == 1 else "s", r["empty_min"], 100 * r["empty_person"]))
        if r["during_old_fall"]:
            out.append("  Still stuck on the last fall when dropped: %d (a new fall cannot show then; counted as missed)" % r["during_old_fall"])
        out += ["  Corrected: the falls recorded as dummy drops were done by a person. " + w for w in r["corrected"]]
        if r["redone"]:
            out.append("  Done again               %d (each with its reason, in trials.jsonl)" % r["redone"])
    out += ["", "Range: where the true rate probably lies (95%). With 10 trials it is wide; say so when you quote it."]
    if any(r["drops"] for r in rows):
        out.append("A dummy does not breathe or move like a person: call these dummy drops, not falls.")
    return "\n".join(out)


def design_text(sim):
    """What the two newest tests say, written by radar_charts beside the report. Empty when neither was done."""
    try:
        with open(os.path.join(results_dir(sim), "newtests.txt")) as f:
            return "\n" + f.read().strip()
    except OSError:
        return ""


def write_report(sim):
    base = results_dir(sim)
    if not os.path.isdir(base):
        return
    with open(os.path.join(base, "report.txt"), "w") as f:
        f.write(report_text(sim).strip() + "\n")
    cols = ["folder", "place", "water", "height_cm", "simulated", "n", "kind", "what", "at", "seconds", "alarms", "first_alarm_s",
            "person_seen", "radar_silent_s", "started_during_old_fall", "ok", "note", "recorded_as", "spot"]
    with open(os.path.join(base, "all_trials.csv"), "w", newline="") as f:
        w = csv.DictWriter(f, cols, extrasaction="ignore")
        w.writeheader()
        for s in sessions(sim):
            for t in s["trials"]:
                w.writerow(dict(t, folder=s["folder"], place=s["place"], water=s["water"],
                                height_cm=s["settings_wanted"]["height_cm"], simulated=s["simulated"]))
    try:                                               # the numbers above are safe whatever happens here
        import radar_charts
        radar_charts.write(sim)
    except Exception as e:
        say("The charts could not be made (%s: %s). The numbers are saved." % (type(e).__name__, e))


def cmd_report(args):
    write_report(args.sim)
    give_back(results_dir(args.sim))
    say(report_text(args.sim))
    say(design_text(args.sim))
    if summarize(args.sim):
        say("\nFiles: %s" % results_dir(args.sim))
    return 0


# ------------------------------------------------------------------ check and watch
def box_facts():
    out = {}
    for key, p in (("model", "/proc/device-tree/model"), ("throttled", "/sys/devices/platform/soc/soc:firmware/get_throttled")):
        try:
            with open(p) as f:
                out[key] = f.read().strip("\0\n ")
        except OSError:
            pass
    return out


def cmd_loopback(args):
    """The Pi's own pins, before the radar is connected: what goes out of pin 8 must come back on pin 10."""
    port = Port(args.port or find_port())
    msg = bytes(range(32, 127)) * 4
    got = b""
    port.write(msg)
    end = time.monotonic() + 2
    while time.monotonic() < end and len(got) < len(msg):
        got += port.read(0.2)
    port.close()
    if got == msg:
        say("  [ OK ]  The Pi's pins work. Turn the box off, take the wire away and connect the radar.")
        return 0
    say("  [FIX ]  %s" % ("Nothing came back. Is one wire on pin 8 and pin 10? They are the 4th and 5th pins of the outer row."
                          if not got else "Some of it came back wrong. Push the wire on firmly and try again."))
    return 1


def cmd_check(args):
    if args.loopback:
        return cmd_loopback(args)
    ok = lambda m: say("  [ OK ]  " + m)
    say("Radar check%s" % (" (SIMULATED)" if args.sim else ""))
    f = box_facts()
    if f.get("model"):
        ok(f["model"])
    thr = int(f.get("throttled") or "0", 16)
    if thr & 0x1:
        say("  [FIX ]  The box is not getting enough power right now. Use a 5 V 2.5 A supply or a fully charged battery, and a short cable.")
    elif thr & 0x10000:
        say("  [ -- ]  Power dipped at some point since the box started. Fine now.")
    r = connect(args)
    ok("the radar answers")
    if args.height is None:
        got = r.settings()
        if got["mode"] != FALL_MODE:
            r.port.close()
            say("  [NEXT]  It is wired correctly, but not in fall detection yet. Run this again with its height from the floor in cm:  "
                "check --height 244")
            return 1
        ok("mode: fall detection")
        ok("its settings: height %s cm, waits %s s, sensitivity %s" % (got["height_cm"], got["fall_s"], got["sensitivity"]))
    else:
        got = r.configure({"height_cm": args.height}, lambda m: say("          " + m))
        ok("fall detection, %d cm above the floor, waits %d s, sensitivity %d" % (got["height_cm"], got["fall_s"], got["sensitivity"]))
    extras = r.switch_extras()
    if r.held:
        say("  [ -- ]  It forgets %s when it loses power. That is fine: VIGIL sets them again at every start, and falls do not depend on them."
            % " and ".join({"still_s": "the lying-still time", "empty_s": "the empty-room time"}[k] for k in r.held))
    bad0 = r.parser.bad
    run_for(r, args.seconds)
    bad = r.parser.bad - bad0
    missing = [n for n in STATES if n not in r.heard]
    if "fall" in missing or "present" in missing:
        say("  [FIX ]  It answers but gives no %s reading. Unplug the box for 10 seconds and run this again."
            % " or ".join(n for n in missing if n in ("fall", "present")))
        r.port.close()
        return 1
    ok("readings arrive (%d damaged in %d s)" % (bad, args.seconds))
    if extras.get("heights") and "heights" in r.heard:
        ok("height bands arrive: each drop can be drawn")
    else:
        say("  [ -- ]  This radar gives no height bands. The tests still work; the charts show movement only.")
    d = r.ask(*Q_EXTRA["measured_height_cm"], tries=1)
    own, told = number(d) if d else None, args.height or got.get("height_cm")
    if own and told and 100 <= own <= 400 and abs(own - told) > 30 and args.height is not None:
        say("  [ -- ]  The radar itself measures %d cm, you said %d. On a table that is normal. On the ceiling, measure again." % (own, told))
    if bad > 5:
        say("  [FIX ]  Too many damaged messages (%d). Shorten or re-solder the TX, RX and GND wires." % bad)
    say("          now: " + describe(r.state))
    r.port.close()
    return 1 if bad > 5 or thr & 0x1 else 0


def describe(st):
    h = st.get("heights")
    bands = "" if not h or not h[0] else ", heights low to high %d/%d/%d/%d%%" % h[1:]
    return "%s, %s, movement %s of 100, %s%s" % (
        {1: "person in view", 0: "nobody in view"}.get(st.get("present"), "person: unknown"),
        {0: "no motion", 1: "still", 2: "moving"}.get(st.get("motion"), "motion: unknown"),
        st.get("move", "?"), {0: "no fall", 1: "FALL"}.get(st.get("fall"), "fall: unknown"), bands)


def cmd_watch(args):
    r = connect(args)
    if args.height is not None:
        r.configure({"height_cm": args.height}, say)
    r.switch_extras()
    say("Press Control-C to stop.")
    last, shown = None, 0.0
    try:
        while True:
            r.step()
            d = "the radar is not answering" if r.quiet_s() > SILENT_S else describe(r.state)
            if d != last and time.monotonic() - shown > 0.5:
                say("%s  %s" % (time.strftime("%H:%M:%S"), d))
                last, shown = d, time.monotonic()
    except KeyboardInterrupt:
        pass
    r.port.close()
    return 0


# ------------------------------------------------------------------ live: real falls to VIGIL
HEARTBEAT_S = 300
RESEND_S = 60                   # while a fall is still open: say so again (VIGIL sends one alert for it, not one a minute)
MODE_CHECK_S = 60


class Reporter:
    """Tells VIGIL Cloud. A fall that could not be sent is kept on the card and tried again until it is."""
    def __init__(self, cfg, sensor_id, room, state_dir):
        self.url = "https://%s/relay/%s/sensor" % (cfg["VIGIL_CLOUD_HOST"], cfg["VIGIL_CAMERA_ID"])
        self.key, self.id, self.room = cfg["VIGIL_STREAM_PASS"], sensor_id, room
        self.file = os.path.join(state_dir, "radar_unsent.json")
        self.key_file = os.path.join(state_dir, "box.key")       # BOX_KEY_V1: made by the box's own program
        self.unsent = []
        self.next_try, self.fails = 0.0, 0
        self._lock = threading.Lock()                  # the watcher adds, the sender takes away
        try:
            with open(self.file) as f:
                self.unsent = [e for e in json.load(f) if e.get("event") in ("fall", "clear")]
        except (OSError, ValueError, AttributeError):
            pass

    def _keep(self):
        try:
            os.makedirs(os.path.dirname(self.file), exist_ok=True)
            save_json(self.file, [e for e in self.unsent if e["event"] != "heartbeat"])
        except OSError:
            pass

    def add(self, event):
        with self._lock:
            if event == "heartbeat":
                if not self.unsent:                    # anything else that gets through says the same
                    self.unsent.append({"event": event, "at": stamp()})
                return
            if self.unsent and self.unsent[-1]["event"] == event:
                return                                 # the same thing is already waiting to be sent
            self.unsent.append({"event": event, "at": stamp()})
            self.next_try = 0.0                        # a fall goes out now, whatever was failing before
            self._keep()

    def post(self, e):
        import urllib.request
        body = json.dumps({"sensor_id": self.id, "room": self.room, "kind": "radar", "event": e["event"], "at": e["at"]}).encode()
        head = {"Content-Type": "application/json", "X-Relay-Key": self.key}
        try:
            with open(self.key_file) as f:
                head["X-Box-Key"] = f.read().strip()
        except OSError:
            pass                                           # a box that has not updated yet has none, and needs none
        req = urllib.request.Request(self.url, data=body, headers=head)
        with urllib.request.urlopen(req, timeout=8) as r:
            return r.status == 200

    def send(self):
        """Send what waits, oldest first. Returns False while something could not be sent."""
        while time.monotonic() >= self.next_try:
            with self._lock:
                e = self.unsent[0] if self.unsent else None
            if e is None:
                return True
            try:
                ok = self.post(e)
            except Exception as err:
                ok = False
                if getattr(err, "code", None) == 403:
                    log("VIGIL refused this box's key, so falls are NOT reported. On the cloud server: vigilctl.py reset-box; trying again")
                else:
                    log("could not reach VIGIL (%s); trying again" % type(err).__name__)
            if not ok:
                self.fails += 1
                self.next_try = time.monotonic() + min(30, 3 * self.fails)
                return False
            self.fails = 0
            with self._lock:
                self.unsent.pop(0)                     # only the sender removes, and only from the front
                if e["event"] != "heartbeat":
                    self._keep()
            if e["event"] != "heartbeat":
                log("told VIGIL: %s" % e["event"])
        return not self.unsent


def log(msg):
    say("[radar] %s %s" % (stamp(), msg))


def load_env(path):
    cfg = {}
    try:
        with open(path) as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    k, v = line.split("=", 1)
                    cfg[k.strip()] = v.strip()
    except OSError:
        pass
    return cfg


def live_loop(args, reporter, stop=lambda: False):
    """Watch forever. The sender runs beside it, so a slow internet never delays noticing a fall."""
    def sender():
        while not stop():
            reporter.send()
            time.sleep(0.2)
    threading.Thread(target=sender, daemon=True).start()
    radar = None
    is_open, last_beat, last_fall, last_mode = False, -1e9, 0.0, 0.0
    while not stop():
        try:
            if radar is None:
                radar = connect(args)
                got = radar.configure({"height_cm": args.height, "fall_s": args.fall_s, "sensitivity": args.sensitivity}, log)
                log("watching: %s" % got)
                last_mode = time.monotonic()
            radar.step()
            now = time.monotonic()
            if radar.quiet_s() > 30 and now - last_mode > 30:
                raise RadarError("the radar stopped answering")
            if now - last_mode > MODE_CHECK_S:
                last_mode = now
                if radar.get("mode") not in (FALL_MODE, None):         # it lost power for a moment and woke up in another mode
                    raise RadarError("the radar left fall detection")
            fall = radar.state.get("fall")
            if fall == 1 and (not is_open or now - last_fall > RESEND_S):
                if not is_open:
                    log("FALL reported")
                is_open, last_fall = True, now
                reporter.add("fall")
            elif fall == 0 and is_open:
                is_open = False
                log("fall cleared")
                reporter.add("clear")
            # a heartbeat means "the radar itself is working", so VIGIL can tell when it is not
            if radar.quiet_s() < SILENT_S and now - last_beat > HEARTBEAT_S:
                last_beat = now
                reporter.add("heartbeat")
        except RadarError as e:
            log("%s Starting it again in 10 s." % e)
            if radar:
                radar.port.close()
                radar = None
            for _ in range(50):
                if stop():
                    return
                time.sleep(0.2)


def cmd_live(args):
    cfg = load_env(os.environ.get("VIGIL_RELAY_ENV", "/etc/vigil-relay.env"))
    missing = [k for k in ("VIGIL_CLOUD_HOST", "VIGIL_CAMERA_ID", "VIGIL_STREAM_PASS") if not cfg.get(k)]
    if missing:
        raise RadarError("This box's VIGIL settings are missing (%s). Run this on the VIGIL box, with sudo." % ", ".join(missing))
    if args.sim:
        raise RadarError("The pretend sensor cannot send real alerts.")
    if args.height is None:
        raise RadarError("Say how high the radar is, in cm:  --height 244")
    live_loop(args, Reporter(cfg, args.sensor_id, args.room, os.environ.get("VIGIL_RELAY_STATE", "/var/lib/vigil-relay")))
    return 0


# ------------------------------------------------------------------ command line
def height(v):
    cm = int(v)
    if not 180 <= cm <= 350:
        raise argparse.ArgumentTypeError("the height is in centimeters from the floor to the radar, 180 to 350 (8 feet = 244)")
    return cm


def parser():
    p = argparse.ArgumentParser(description="VIGIL bathroom radar (DFRobot C1001)")
    sub = p.add_subparsers(dest="cmd", required=True)
    c = {n: sub.add_parser(n) for n in ("check", "watch", "test", "report", "relabel", "live")}
    for n, x in c.items():
        x.add_argument("--sim", action="store_true", help="rehearse with a pretend sensor")
        x.add_argument("--port", help=argparse.SUPPRESS)
        if n not in ("report", "relabel"):
            x.add_argument("--height", type=height, required=n == "test", help="floor to radar, in cm")
    c["check"].add_argument("--loopback", action="store_true", help="test the Pi's own pins with one wire, no radar")
    c["check"].add_argument("--seconds", type=int, default=10, help=argparse.SUPPRESS)
    c["relabel"].add_argument("--folder", required=True, help="the test's folder name")
    c["relabel"].add_argument("--why", required=True, help="who fell, and why it was recorded as a dummy")
    t = c["test"]
    t.add_argument("--place", required=True, help="which room, for example upstairs-bath")
    t.add_argument("--water", required=True, choices=("off", "on"), help="is the shower running?")
    t.add_argument("--empty-min", type=float, default=10)
    t.add_argument("--moves", type=int, default=10)
    t.add_argument("--drops", type=int, default=10)
    t.add_argument("--mat-falls", type=int, default=0, help="controlled falls by an adult volunteer, dry room only")
    t.add_argument("--pilot", action="store_true", help="the short first test in a dry room: 4 movements, 4 dummy drops, 4 adult mat falls")
    t.add_argument("--quick", action="store_true", help="the short version: about 10 minutes a room, the shower on for about 9")
    t.add_argument("--confirm", action="store_true", help="new falls by a person against look-alikes, in a dry room: about 25 minutes")
    t.add_argument("--room-check", action="store_true", help="an empty bathroom: quiet, fan, flush, shower. No falls")
    t.add_argument("--new", action="store_true", help="start again instead of carrying on")
    t.add_argument("--move-s", type=float, default=30, help=argparse.SUPPRESS)
    t.add_argument("--fall-window-s", type=float, default=45, help=argparse.SUPPRESS)
    t.add_argument("--count-s", type=int, default=5, help=argparse.SUPPRESS)
    t.add_argument("--leave-s", type=int, default=30, help=argparse.SUPPRESS)
    t.add_argument("--clear-s", type=float, default=120, help=argparse.SUPPRESS)
    for x in (t, c["live"]):
        x.add_argument("--fall-s", type=int, default=DEFAULTS["fall_s"], help="seconds it waits before calling it a fall")
        x.add_argument("--sensitivity", type=int, default=DEFAULTS["sensitivity"], choices=(0, 1, 2, 3))
    c["live"].add_argument("--room", default="Bathroom")
    c["live"].add_argument("--sensor-id", default="bathroom-1")
    return p


def main(argv=None):
    args = parser().parse_args(argv)
    sim = None
    try:
        if args.sim and args.cmd not in ("report", "relabel", "live"):
            sys.path.insert(0, HERE)
            import radar_sim
            sim = radar_sim.start(people=True)
            args.port = sim.path
        return {"check": cmd_check, "watch": cmd_watch, "test": cmd_test, "report": cmd_report, "relabel": cmd_relabel, "live": cmd_live}[args.cmd](args)
    except RadarError as e:
        say("  [FIX ]  %s" % e)
        return 1
    except KeyboardInterrupt:
        return 130
    finally:
        if sim:
            sim.stop()


if __name__ == "__main__":
    sys.exit(main())
