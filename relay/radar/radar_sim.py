#!/usr/bin/env python3
"""RADAR_SIM_V1: a pretend C1001 on a pretend serial port, for the tests and for rehearsing (--sim).
It follows the same wire format as the real one, including what makes the real one awkward: silent
for a while after power-up, a mode change or a restart; settings that only count after a restart;
reports it sends by itself; and (when asked) noise, damaged messages and a loose wire.
It says nothing about how well the real radar detects falls."""
import os
import pty
import random
import select
import struct
import threading
import time
import tty

import vigil_radar as vr


class Sim:
    def __init__(self, boot_s=0.3, people=False, mode=2, seed=1):
        self.master, self.slave = pty.openpty()
        tty.setraw(self.master)
        tty.setraw(self.slave)
        self.path = os.ttyname(self.slave)
        self.boot_s, self.people = boot_s, people
        self.rng = random.Random(seed)
        self.saved = {"mode": mode, "height_cm": 270, "fall_s": 30, "sensitivity": 1, "still_s": 60, "empty_s": 30, "break_height_cm": 60}
        self.active = dict(self.saved)
        self.st = {"present": 0, "motion": 0, "move": 0, "fall": 0, "still_too_long": 0}
        self.quiet_until = time.monotonic() + boot_s
        self.noise = 0.0                 # chance that an answer is damaged
        self.junk = b""                  # sent in front of every answer
        self.unplugged = False
        self.echo = False                # TX and RX touching
        self.refuse_settings = False
        self.save_s = 0.0                # like the real one: a setting written this shortly before a restart is lost
        self.forgets_switches = False    # the same for the height bands
        self.forgets = ()                # settings it takes but never saves
        self._flash, self._wrote = dict(self.saved), {}
        self.heights = (0, 0, 0, 0, 0)   # points, then the share in each half meter
        self.offers = True               # False: firmware without height bands
        self.switches = {(0x83, 0x95): 0, (0x83, 0x94): 0}
        self.restarts, self.asked, self.writes = 0, 0, []
        self._stop = False
        self._lock = threading.Lock()
        threading.Thread(target=self._run, daemon=True).start()
        if people:
            threading.Thread(target=self._people, daemon=True).start()

    # ---- what the tests do to it
    def set(self, **kw):
        """The room changed: the radar reports the change by itself."""
        for k, v in kw.items():
            if self.st.get(k) != v:
                self.st[k] = v
                c, q = vr.Q[k]
                self._send(vr.frame(c, q & 0x7F, bytes([v])))

    def power_cut(self, mode=None):
        self.active = dict(self.saved)
        if mode:
            self.saved["mode"] = self.active["mode"] = mode
        self.st.update(present=0, motion=0, move=0, fall=0, still_too_long=0)
        self.quiet_until = time.monotonic() + self.boot_s

    def stop(self):
        self._stop = True
        time.sleep(0.06)
        for fd in (self.master, self.slave):
            try:
                os.close(fd)
            except OSError:
                pass

    # ---- the radar's side of the wire
    def _send(self, data):
        if self.unplugged or time.monotonic() < self.quiet_until:
            return
        if self.noise and self.rng.random() < self.noise:
            b = bytearray(data)
            b[self.rng.randrange(len(b))] ^= 1 << self.rng.randrange(8)
            data = bytes(b)
        with self._lock:
            try:
                os.write(self.master, self.junk + data)
            except OSError:
                pass

    def _run(self):
        p = vr.Parser()
        by_q = {v: k for k, v in vr.Q.items()}
        by_set = {(c, k): (n, size) for n, (c, k, size) in vr.SET.items()}
        while not self._stop:
            try:
                if not select.select([self.master], [], [], 0.05)[0]:
                    continue
                data = os.read(self.master, 512)
            except (OSError, ValueError):
                return
            if self.echo:
                os.write(self.master, data)
                continue
            for ctrl, cmd, d in p.feed(data):
                if self.unplugged or time.monotonic() < self.quiet_until:
                    continue                                       # nobody listening: the question is lost
                self.asked += 1
                if (ctrl, cmd) in by_q:
                    n = by_q[(ctrl, cmd)]
                    if n in self.st:
                        if self.active["mode"] != vr.FALL_MODE and n in ("fall", "still_too_long"):
                            continue
                        self._send(vr.frame(ctrl, cmd, bytes([self.st[n]])))
                    else:
                        size = {"mode": 1, "sensitivity": 1, "height_cm": 2, "break_height_cm": 2}.get(n, 4)
                        self._send(vr.frame(ctrl, cmd, int(self.saved[n] if n != "mode" else self.active[n]).to_bytes(size, "big")))
                elif not self.offers and ctrl == 0x83 and cmd in (0x95, 0x94, 0x15, 0x14, 0x8E, 0x92, 0x90):
                    continue
                elif (ctrl, cmd) in self.switches:
                    self._send(vr.frame(ctrl, cmd, bytes([self.switches[(ctrl, cmd)]])))
                elif (ctrl, cmd | 0x80) in self.switches and len(d) == 1:
                    self.switches[(ctrl, cmd | 0x80)] = d[0]
                    self._send(vr.frame(ctrl, cmd, d))
                elif (ctrl, cmd) == (0x83, 0x8E):
                    n = self.heights[0]
                    self._send(vr.frame(ctrl, cmd, bytes([n >> 8, n & 0xFF]) + bytes(self.heights[1:])))
                elif (ctrl, cmd) == (0x83, 0x92):
                    self._send(vr.frame(ctrl, cmd, struct.pack(">hh", -12, 40)))
                elif (ctrl, cmd) == (0x83, 0x90):
                    self._send(vr.frame(ctrl, cmd, (231).to_bytes(2, "big")))
                elif (ctrl, cmd) in by_set and len(d) == by_set[(ctrl, cmd)][1]:
                    n = by_set[(ctrl, cmd)][0]
                    self.writes.append(n)
                    if not self.refuse_settings:
                        self.saved[n] = int.from_bytes(d, "big")
                        self._wrote[n] = time.monotonic()
                    self._send(vr.frame(ctrl, cmd, d))
                elif (ctrl, cmd) == (0x02, 0x08):
                    self.saved["mode"] = d[0]
                    self.active = dict(self.saved)
                    self.quiet_until = time.monotonic() + self.boot_s
                elif (ctrl, cmd) == (0x01, 0x02):
                    self._send(vr.frame(ctrl, cmd, d))
                    self.restarts += 1
                    for n, at in self._wrote.items():
                        if n in self.forgets or time.monotonic() - at < self.save_s:
                            self.saved[n] = self._flash[n]
                        else:
                            self._flash[n] = self.saved[n]
                    self._wrote = {}
                    for q in self.switches if self.forgets_switches else ():
                        self.switches[q] = 0
                    self.active = dict(self.saved)
                    self.quiet_until = time.monotonic() + self.boot_s

    def _people(self):
        """Rehearsals: somebody comes and goes, and now and then there is a "fall"."""
        while not self._stop:
            time.sleep(self.rng.uniform(4, 9))
            self.set(present=1, motion=self.rng.choice((1, 2)), move=self.rng.randrange(5, 90))
            self.heights = (self.rng.randrange(20, 60), 10, 25, 40, 25)
            if self.rng.random() < 0.3:
                self.heights = (30, 85, 15, 0, 0)
                time.sleep(self.active["fall_s"])
                self.set(fall=1)
                time.sleep(8)
                self.set(fall=0)
            else:
                time.sleep(3)
                self.set(present=0, motion=0, move=0)
                self.heights = (0, 0, 0, 0, 0)


def start(**kw):
    s = Sim(**kw)
    if kw.get("people"):
        vr.START_S = min(vr.START_S, 1.0)                          # a rehearsal need not wait 10 s each time
        vr.GAP_S, vr.SAVE_S = vr.START_S * 0.15, vr.START_S
        import sys
        main = sys.modules.get("__main__")
        if main is not None and hasattr(main, "START_S"):
            main.START_S = vr.START_S
            main.GAP_S, main.SAVE_S = vr.GAP_S, vr.SAVE_S
    return s
