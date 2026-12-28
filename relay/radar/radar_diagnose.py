#!/usr/bin/env python3
"""RADAR_DIAGNOSE_V1: why does the C1001 not keep its settings?

"check" only says that a setting did not stick. This shows what the radar really answers, before and after writing,
and before and after its restart, so the cause can be read instead of guessed. It writes slowly, one setting at a time
with a pause, the way DFRobot's own library does; if that is all that was needed, the settings are then saved.
It never sends an alert, and it changes nothing but the five settings "check" also sets.

    sudo python3 radar_diagnose.py --height 244
"""
import argparse
import os
import sys
import time

for _p in ("/opt/vigil-radar", os.path.dirname(os.path.abspath(__file__))):   # the copy beside this file wins
    if os.path.exists(os.path.join(_p, "vigil_radar.py")):
        sys.path.insert(0, _p)
import vigil_radar as vr  # noqa: E402

INFO = {"model": (0x02, 0xA1), "hardware": (0x02, 0xA3), "firmware": (0x02, 0xA4)}
PAUSE_S = 1.5


def talk(port, ctrl, cmd, data=b"\x0f", listen=1.0, whole=False):
    """Send one message. Returns (the data of its answer or None, the other messages heard meanwhile).
    whole: keep listening for the full time, which also leaves the radar in peace after a write."""
    p, answer, other = vr.Parser(), None, []
    port.write(vr.frame(ctrl, cmd, data))
    end = time.monotonic() + listen
    while time.monotonic() < end:
        for c, k, d in p.feed(port.read(end - time.monotonic())):
            if (c, k) == (ctrl, cmd) and answer is None:
                answer = d
            else:
                other.append("%02x %02x: %s" % (c, k, d.hex()))
        if answer is not None and not whole:
            break
    return answer, other


def shown(data):
    return "no answer" if data is None else "%s (raw %s)" % (vr.number(data), data.hex(" ") or "empty")


def read_all(port, title, say):
    say(title)
    out = {}
    for name in ("mode",) + tuple(vr.SET):
        d, _ = talk(port, *vr.Q[name])
        if d is None:
            d, _ = talk(port, *vr.Q[name])
        out[name] = vr.number(d)
        say("    %-12s %s" % (name, shown(d)))
    return out


def diagnose(port, height, say=print, pause=PAUSE_S):
    want = dict(vr.DEFAULTS, height_cm=height)
    say("RADAR DIAGNOSIS")
    for name, q in INFO.items():
        d, _ = talk(port, *q)
        say("    %-12s %s" % (name, "no answer" if d is None else d.decode("ascii", "replace").strip("\0 ")))
    read_all(port, "1. As it is now", say)
    say("2. Writing slowly, one at a time")
    kept = {}
    for name, (ctrl, cmd, size) in vr.SET.items():
        data = int(want[name]).to_bytes(size, "big")
        d, other = talk(port, ctrl, cmd, data, listen=pause, whole=True)
        back, _ = talk(port, *vr.Q[name])
        kept[name] = vr.number(back)
        say("    %-12s sent %s, it said %s, now %s" % (name, want[name], shown(d), shown(back)))
        if other:
            say("                 also heard " + "; ".join(other[:4]))
    time.sleep(pause)
    d, _ = talk(port, 0x01, 0x02, listen=2.0)
    say("3. Restarting the radar, it said %s" % shown(d))
    time.sleep(vr.START_S + 2 * pause)
    after = read_all(port, "4. After the restart", say)
    before_ok = all(kept[k] == want[k] for k in vr.SET)
    lost = [k for k in vr.SET if after[k] != want[k]]
    if not lost and after["mode"] == vr.FALL_MODE:
        verdict = "KEPT: written slowly, the settings are saved. Run the check again."
    elif before_ok:
        verdict = "LOST AT RESTART: it takes the settings, then forgets them: " + ", ".join(lost)
    else:
        verdict = "REFUSED: it does not take: " + ", ".join(k for k in vr.SET if kept[k] != want[k])
    say("RESULT  " + verdict)
    return verdict


def main(argv=None):
    a = argparse.ArgumentParser()
    a.add_argument("--height", type=int, default=244)
    a.add_argument("--port")
    args = a.parse_args(argv)
    if not 180 <= args.height <= 350:
        a.error("--height is the floor to the radar in cm, 180 to 350")
    try:
        r = vr.connect(args)
        try:
            diagnose(r.port, args.height, lambda m: print(m, flush=True))
        finally:
            r.port.close()
    except vr.RadarError as e:
        print("  [FIX ]  %s" % e)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
