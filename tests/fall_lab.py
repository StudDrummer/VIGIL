#!/usr/bin/env python3
"""FALL_LAB_V1: guided fall test that RECORDS every trial.

Run on the Jetson, with VIGIL running and the camera seeing the whole room:

    tmux new -s lab        (keeps running if the connection drops; reattach: tmux attach -t lab)
    python3 ~/VIGIL/tests/fall_lab.py

For each trial it tells you what to do, counts down, then (a) checks whether
VIGIL raised a fall alert and (b) saves the stick figures of the last 40 s
(fall_probes/NN_label.json). At the end it prints the score and packs every
recording into ~/vigil_fall_lab.tar.gz, so the detector can be replayed and
tuned on YOUR falls, not made-up ones.

Use a thick mattress or crash pad for every fall. Stop at any time with Ctrl-C:
everything recorded so far is kept and packed.

    python3 ~/VIGIL/tests/fall_lab.py --video

    python3 ~/VIGIL/tests/fall_lab.py --night      (FALL_LAB_V2) the same trials with the lights off
    python3 ~/VIGIL/tests/fall_lab.py --two-people (adds a trial where one of two people falls)
    python3 ~/VIGIL/tests/fall_lab.py --soak 120   (2 hours of ordinary life: false alerts per hour,
                                                    Jetson temperature and slow-downs; nobody falls)

    python3 ~/VIGIL/tests/fall_lab.py --quick          (QUICK_LAB_V1) alone and hands-free, about 20 minutes: beeps
                                                    say when to start and stop, names are checked during the
                                                    same trials, wrong ones are repeated once, models compared after
    python3 ~/VIGIL/tests/fall_lab.py --quick --night --redo   (or without --night) only what went wrong last time
    python3 ~/VIGIL/tests/fall_lab.py --quick --night  the 12 that matter in the dark, about 15 minutes

--video also saves a short video clip of each trial in fall_probes/videos/ (MODEL_CHECK_V1), so a
different pose model can be compared on exactly these trials with tools/pose_compare.py. The
clips stay on the Jetson: they are never packed into the file you send. Delete them with
rm -r ~/passive-health-moniter/fall_probes/videos when you are done.
"""
import json
import os
import sqlite3
import subprocess
import sys
import tarfile
import time
import threading
import urllib.request

BASE = os.environ.get("VIGIL_JETSON_DIR", os.path.expanduser("~/passive-health-moniter"))
LOGS = [os.path.join(BASE, p) for p in ("camera.log", "logs/camera.log")]
PROBES = os.path.join(BASE, "fall_probes")
FLAG = "/dev/shm/vigil_probe"
LAB_FLAG = "/dev/shm/vigil_lab"     # LAB_MODE_V1: the server records lab falls quietly while this is fresh
DB = os.path.join(BASE, "vigil.db")
UNIT = os.environ.get("VIGIL_CAMERA_UNIT", "vigil-camera")
STARTED = time.time()
GAP_S = 32           # the detector waits 30 s between alerts

# (label, is_fall, instructions, seconds to do it and stay)
TRIALS = [
    ("walk", False, "Walk normally back and forth across the room.", 20),
    ("sit_chair_fast", False, "Walk to a chair and drop into it briskly, as you would when tired.", 20),
    ("bend_pick_up", False, "Bend down, pick something up off the floor, stand up.", 15),
    ("crouch_10s", False, "Crouch or squat, hold 10 seconds, stand up.", 20),
    ("lie_bed", False, "Lie down on the bed or couch the normal way. Stay 10 seconds.", 25),
    ("couch_slouch_fidget", False, "Sit on the couch or a low chair, slouch, shift around, lean forward and back, "
     "reach for things, the way people really sit for a while (the Nov 16 false alarms). Keep it up 45 s.", 50),
    ("sit_floor_on_purpose", False, "Sit down on the floor on purpose, cross-legged, like you would to talk or eat. Stay 20 s.", 35),
    ("kneel_look_under", False, "Kneel and look under the bed or couch for 10 seconds, then stand.", 20),
    ("fall_forward", True, "From KNEELING by the mattress, fall forward onto it. Stay still 20 s.", 30),
    ("fall_sideways", True, "From KNEELING, fall sideways onto the mattress. Stay still 20 s.", 30),
    ("fall_backward_sit", True, "From SQUATTING, fall back onto your bottom on the mattress, then lie back. Stay 20 s.", 30),
    ("fall_toward_camera", True, "Kneel facing the camera and fall forward TOWARD the camera onto the mattress. Stay 20 s.", 30),
    ("fall_slump_chair_to_floor", True, "Sit on a chair at the mattress edge, slide off onto the mattress quickly, end SITTING on it. Stay 25 s.", 40),
    ("fall_slow_collapse", True, "From standing, sink slowly (about 3 s) down to the mattress as if fainting, end lying. Stay 20 s.", 30),
    ("fall_behind_furniture", True, "Fall onto the mattress where a chair or table partly hides you. Stay 20 s.", 30),
    # FALL_LAB_V2: what the 2025-26 fall studies say real homes get wrong
    ("stumble_catch", False, "Walk, stumble and catch yourself on a chair or the wall WITHOUT going down. Keep walking.", 15),
    ("lie_floor_stretch", False, "Lie down on the floor on purpose, like stretching, for 30 seconds, then get up.", 40),
    ("fall_then_get_up", True, "From KNEELING, fall onto the mattress, stay still 10 s, then get up and walk away.", 30),
    ("fall_stay_down_75s", True, "From KNEELING, fall onto the mattress and STAY DOWN 75 seconds. VIGIL should "
     "alert exactly once: one fall is one alert, and reminders come from the server later.", 85),
]
TWO_PEOPLE = ("fall_two_people", True, "Two people in the room: one walks around, the other falls from KNEELING onto "
              "the mattress and stays still 20 s.", 30)


# QUICK_LAB_V1: in the dark only what night vision can change: names, sitting low, and the harder falls
# (LAB_1224_V1: and the ones that went wrong by day on 2026-12-24)
QUICK_NIGHT = ("walk", "lie_bed", "couch_slouch_fidget", "sit_floor_on_purpose", "kneel_look_under", "fall_forward",
               "fall_backward_sit", "fall_sideways", "fall_toward_camera",
               "fall_slump_chair_to_floor", "fall_slow_collapse", "fall_behind_furniture")
QUICK_REST_S = 15    # enough to read the next step; the full GAP_S only when an alert or a fall came before


def log_size():
    for p in LOGS:
        if os.path.exists(p):
            return p, os.path.getsize(p)
    return None, 0


def db_max():
    """Highest alert id so far. LAB_DB_V1: the lab scores from the alerts VIGIL actually stored."""
    try:
        c = sqlite3.connect("file:%s?mode=ro" % DB, uri=True, timeout=5)
        n = c.execute("SELECT COALESCE(MAX(id),0) FROM alerts").fetchone()[0]
        c.close()
        return n
    except sqlite3.Error:
        return None


def db_fall_rows(last_id):
    """FALL_LAB_V2: (id, detected_at, payload) of every fall alert stored since the mark."""
    try:
        c = sqlite3.connect("file:%s?mode=ro" % DB, uri=True, timeout=5)
        rows = c.execute("SELECT id, detected_at, payload FROM alerts WHERE alert_type='fall' AND id > ? ORDER BY id",
                         (last_id,)).fetchall()
        c.close()
        return rows
    except sqlite3.Error:
        return []


def alert_timing(rows, t0):
    """Seconds from the start of the trial to the first fall alert, extra fall alerts (duplicates),
    and whether a "still on the floor" alert came."""
    from datetime import datetime
    first, falls, floor = None, 0, False
    for _id, at, payload in rows:
        if "floor" in str(payload).lower():
            floor = True
            continue
        falls += 1
        if first is None:
            try:
                first = round(datetime.fromisoformat(str(at)[:19]).timestamp() - t0, 1)
            except ValueError:
                pass
    return first, max(0, falls - 1), floor


def db_falls_since(last_id):
    try:
        c = sqlite3.connect("file:%s?mode=ro" % DB, uri=True, timeout=5)
        rows = c.execute("SELECT id, detected_at, payload FROM alerts WHERE alert_type='fall' AND id > ? ORDER BY id",
                         (last_id,)).fetchall()
        c.close()
        return ["alert #%d at %s: %s" % (r[0], r[1], r[2]) for r in rows]
    except sqlite3.Error:
        return []


def journal(since):
    """The camera's log when VIGIL runs as a systemd service (no camera.log file)."""
    try:
        out = subprocess.run(["journalctl", "-u", UNIT, "-o", "cat", "--no-pager", "--since", "@%d" % int(since)],
                             capture_output=True, text=True, timeout=20)
        return out.stdout.splitlines() if out.returncode == 0 else []
    except (OSError, subprocess.TimeoutExpired):
        return []


def camera_url():
    """The camera address VIGIL itself uses: VIGIL_RTSP_URL, or the running camera process's --source."""
    u = os.environ.get("VIGIL_RTSP_URL")
    if u:
        return u
    for pid in os.listdir("/proc"):
        if not pid.isdigit():
            continue
        try:
            args = open("/proc/%s/cmdline" % pid, "rb").read().split(b"\0")
        except OSError:
            continue
        if any(a.endswith(b"activity_monitor.py") for a in args) and b"--source" in args:
            i = args.index(b"--source")
            if i + 1 < len(args):
                return args[i + 1].decode()
    return None


class Clip:
    """MODEL_CHECK_V1: records one trial from the camera, with each frame's time, for tools/pose_compare.py."""

    def __init__(self, url):
        import cv2
        self.cv2 = cv2
        self.cap = cv2.VideoCapture(url)
        self.ok = self.cap.isOpened()
        self.rec = None
        self.lock = threading.Lock()
        if self.ok:
            threading.Thread(target=self._run, daemon=True).start()

    def _run(self):
        while True:
            ok, frame = self.cap.read()
            if not ok:
                time.sleep(0.05)
                continue
            with self.lock:
                if self.rec is not None:
                    w, times = self.rec
                    h0, w0 = frame.shape[:2]
                    if w0 > 960:
                        frame = self.cv2.resize(frame, (960, int(h0 * 960 / w0)))
                    if w is None:
                        path = self.path
                        w = self.cv2.VideoWriter(path, self.cv2.VideoWriter_fourcc(*"mp4v"), 15.0,
                                                 (frame.shape[1], frame.shape[0]))
                        self.rec = (w, times)
                    w.write(frame)
                    times.append(time.time())

    def start(self, path):
        with self.lock:
            self.path = path
            self.rec = (None, [])

    def stop(self):
        with self.lock:
            if self.rec is None:
                return
            w, times = self.rec
            self.rec = None
        if w is not None:
            w.release()
            with open(self.path + ".json", "w") as f:
                json.dump({"times": times}, f)


def lab_flag(on=True):
    try:
        if on:
            with open(LAB_FLAG, "w") as f:
                f.write(str(int(time.time())))
        elif os.path.exists(LAB_FLAG):
            os.remove(LAB_FLAG)
    except OSError:
        pass


def falls_since(path, offset, t0=None, last_id=None):
    """Fall decisions since the mark: from the alerts table (primary), else the camera log."""
    if last_id is not None:
        return db_falls_since(last_id)
    if path:
        with open(path, errors="replace") as f:
            f.seek(offset)
            # only real alert decisions: "[FALL] track=..." (LAB_FIX_V1: not "[FALL] 2 furniture zone(s) loaded")
            return [l.strip() for l in f if l.startswith("[FALL] track=")]
    return [l.strip() for l in journal(t0 or time.time()) if l.startswith("[FALL] track=")]


def countdown(s, msg, each=None):
    for r in range(s, 0, -1):
        sys.stdout.write("\r    %s %2ds " % (msg, r)); sys.stdout.flush(); time.sleep(1)
        if each:
            each(s - r + 1)
    print("\r    %s done.   " % msg)


def perform(name, secs, tick=None):
    """The trial itself. LONG_TRIAL_V1: the camera remembers the last 40 s, so a longer trial is also saved
    every 34 s on the way; before, a fall at the start of the 75 s trial was missing from its own recording."""
    def save(done):
        if done % 34 == 0 and secs - done > 2:
            with open(FLAG, "w") as f:
                f.write("%s_part%d" % (name, done // 34))
        if tick:
            tick(done)
    countdown(secs, "go", save)                  # one countdown to the end: "done" is shown only when it is over


def beep(n=1):
    sys.stdout.write("\a")
    for _ in range(n - 1):
        time.sleep(0.4)
        sys.stdout.write("\a")
    sys.stdout.flush()


def one_trial(i, label, is_fall, secs, clip, stamp, tick=None):
    """One trial: do it, save the recording, and read what VIGIL decided."""
    lab_flag(True)
    path, off = log_size()
    t0, last_id = time.time(), db_max()
    name = "%s_%02d_%s" % (stamp, i, label)
    if clip:
        clip.start(os.path.join(PROBES, "videos", name + ".mp4"))
    countdown(3, "get ready")
    if tick:
        beep()
    perform(name, secs, tick)
    if tick:
        beep(2)
    if clip:
        clip.stop()
    with open(FLAG, "w") as f:
        f.write(name)
    time.sleep(2.5)                        # the camera saves the recording within 1 s
    hits = falls_since(path, off, t0, last_id)
    ok = bool(hits) == is_fall
    first, dups, floor = alert_timing(db_fall_rows(last_id), t0) if last_id is not None else (None, 0, False)
    if label.startswith("fall_stay_down") and (dups or (first is not None and floor)):
        ok = False                             # FALL_EPISODE_V1: one stay on the floor is one alert
    r = {"label": label, "is_fall": is_fall, "alerted": bool(hits), "log": hits, "probe": name,
         "first_alert_s": first, "duplicates": dups, "floor_alert": floor, "right": ok, "last_id": last_id}
    print("    %s  VIGIL %s%s%s%s" % ("RIGHT" if ok else "WRONG", "raised a fall alert" if hits else "stayed quiet",
                                  " after %.0f s" % first if first is not None else "",
                                  ", %d duplicate(s)" % dups if dups else "",
                                  " (on-the-floor alert)" if floor else ""))
    return r


def typed(wait):
    """What was typed during the last `wait` seconds, or None."""
    import select
    t0 = time.time()
    if not sys.stdin.isatty():
        time.sleep(wait)
        return None
    ready = select.select([sys.stdin], [], [], wait)[0]
    if not ready:
        return None
    line = sys.stdin.readline().strip().lower()
    time.sleep(max(0, wait - (time.time() - t0)))
    return line


def rest(secs, last_id):
    """Counts down to the next trial. Enter pauses, r repeats the last one. An alert that arrives late makes the
    rest long again, so the detector's 30 s wait never hides the next trial. Returns "r" or None."""
    left, longer = secs, secs >= GAP_S
    while left > 0:
        sys.stdout.write("\r    starts in %2d s   (Enter = pause, r = repeat the last one)  " % left)
        sys.stdout.flush()
        key = typed(1)
        left -= 1
        if key == "r":
            return "r"
        if key is not None:
            input("\n    Paused. Press Enter to go on...")
            left = max(left, 5)
        if not longer and last_id is not None and db_fall_rows(last_id):
            left, longer = GAP_S, True
    print()
    return None


def failed_labels(night):
    """REDO_V1: the trials that went wrong at least once in the last short lab, without _night and _again."""
    path = os.path.join(PROBES, "lab_results_quick%s.json" % ("_night" if night else ""))
    try:
        with open(path) as f:
            return {r["label"].replace("_again", "").replace("_night", "") for r in json.load(f) if not r["right"]}
    except (OSError, ValueError):
        return set()


def quick(trials, night, clip, who, tag=""):
    """QUICK_LAB_V1: every trial without touching the keyboard, for one person alone in the house. The rest is
    only as long as it has to be, and who VIGIL says is in view is noted during every trial."""
    import identity_lab as ident
    idmap = ident.names()
    saved = os.path.join(PROBES, "lab_results_quick%s%s.json" % ("_night" if night else "", tag))
    results = []
    if os.path.exists(saved):
        try:
            prev = json.load(open(saved))
        except ValueError:
            prev = []
        if prev and not prev[-1].get("finished") and input("Carry on after trial %d? (Y/n) " % len(prev)).lower() != "n":
            results = prev
        else:
            os.replace(saved, "%s_%s.json" % (saved[:-5], time.strftime("%m%d_%H%M%S")))
    had = {r["label"] for r in results}
    todo = [t for t in trials if t[0] not in had]
    again = not todo
    stamp, n, last = time.strftime("%m%d%H%M"), len(results), results[-1] if results else None

    def late(r):
        """An alert that came after the trial's own window still belongs to that trial."""
        rows = db_fall_rows(r["last_id"]) if r.get("last_id") is not None else []
        if rows and not r["alerted"]:
            r.update(alerted=True, late=True, right=r["is_fall"], log=["late alert #%s" % rows[0][0]])
            print("    (a late alert came for %s: %s)" % (r["label"], "RIGHT" if r["right"] else "WRONG"))

    beep()
    while True:
        if not todo and not again:                         # a wrong result once more: a fluke or a real problem?
            again = True
            if last:
                rest(QUICK_REST_S, last.get("last_id"))
                late(last)
            wrong = {r["label"] for r in results if not r["right"]}
            todo = [(l + "_again", f, h, s_) for l, f, h, s_ in trials if l in wrong]
            if todo:
                print("\n%d to repeat once, to tell a fluke from a real problem." % len(todo))
        if not todo:
            break
        label, is_fall, how, secs = todo[0]
        print("\n[%d, %d left] %s%s" % (n + 1, len(todo), "FALL: " if is_fall else "", how))
        if last:                                       # LAB_1224_V1: staying low counts as still being on the floor
            print("    FIRST stand all the way up and walk around the room for 10 seconds.")
        key = rest(GAP_S if last and (last["is_fall"] or last["alerted"]) else QUICK_REST_S, last and last.get("last_id"))
        if key == "r" and last:
            t = [x for x in trials if x[0] == last["label"].replace("_again", "")][0]
            todo.insert(0, (last["label"],) + t[1:])
            results.pop()
            for f in ("%s.json", "videos/%s.mp4", "videos/%s.mp4.json"):    # the spoiled take must not be scored
                f = os.path.join(PROBES, f % last["probe"])
                if os.path.exists(f):
                    os.remove(f)
            last = dict(last, is_fall=True)                # the long rest: it may have raised an alert
            print("    Repeating %s." % last["label"])
            last_id, last = last["last_id"], None
            rest(GAP_S, last_id)
            n -= 1
            json.dump(results, open(saved, "w"), indent=1)
            continue
        if last:
            late(last)
        seen = []

        def tick(done):
            s_ = ident.sample(idmap)
            if s_ is not None:
                seen.append((done, "trial", s_[0], s_[1]))
        n += 1
        last = one_trial(n, label, is_fall, secs, clip, stamp, tick)
        there = [x for x in seen if x[2] or x[3]]
        last["who"] = dict(ident.score(there, who, []), person=who, seen=len(there), checks=len(seen)) if there else \
            {"person": who, "seen": 0, "checks": len(seen)}
        results.append(last)
        todo.pop(0)
        json.dump(results, open(saved, "w"), indent=1)
    if last:
        late(last)
        last["finished"] = True
    json.dump(results, open(saved, "w"), indent=1)
    named = [r["who"] for r in results if r.get("who", {}).get("seen")]
    tot = sum(w["seen"] for w in named)
    if tot:
        print("\nYour name: right %d%%, someone else's name %d%%, no name %d%% of the time you were seen" % tuple(
            round(100 * sum(w[k] * w["seen"] for w in named) / tot) for k in ("right", "wrong", "unsure")))
    return results, os.path.basename(saved)


def drop_half_clip(path, results):
    """A trial stopped half way is done again later: its half clip must not count in the model comparison."""
    if path and os.path.basename(path)[:-4] not in {r["probe"] for r in results}:
        for f in (path, path + ".json"):
            if os.path.exists(f):
                os.remove(f)


def compare_after(part="day"):
    """The model comparison needs nobody: it runs by itself on the clips just saved."""
    py = os.path.expanduser("~/vigil-models/bin/python3")
    tool = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "tools", "pose_compare.py")
    out = os.path.join(PROBES, "pose_compare_%s.txt" % part)
    print("\nYou are done with the camera. Now comparing the models on your clips; leave this running (up to two hours).\n")
    with open(out, "w") as f:
        try:
            p = subprocess.Popen([py if os.path.exists(py) else "python3", tool, "--only", part], cwd=BASE, stdout=subprocess.PIPE,
                                 stderr=subprocess.STDOUT, text=True)
        except OSError as e:
            print("The comparison could not start: %s" % e)
            return
        for line in p.stdout:
            sys.stdout.write(line)
            f.write(line)
        p.wait()


def pack(results, name="lab_results.json"):
    with open(os.path.join(PROBES, name), "w") as f:
        json.dump(results, f, indent=1)
    out = os.path.expanduser("~/vigil_fall_lab.tar.gz")
    with tarfile.open(out, "w:gz") as tz:
        tz.add(PROBES, arcname="fall_probes",
               filter=lambda ti: None if "/videos" in ti.name else ti)   # clips never leave the Jetson
        for p in LOGS:
            if os.path.exists(p):
                tz.add(p, arcname="camera.log")
                break
        else:
            jl = os.path.join(PROBES, "camera_journal.log")
            with open(jl, "w") as f:
                f.write("\n".join(journal(STARTED - 60)))
            tz.add(jl, arcname="camera.log")
    print("\nPacked: %s  (send this file)" % out)


def preflight():
    """PREFLIGHT_V1: prove everything works before anyone falls on a mattress."""
    ok = True
    def line(good, msg):
        nonlocal ok
        ok = ok and good
        print("  [%s] %s" % (" OK " if good else "FIX ", msg))
    path, size = log_size()
    if path:
        line(time.time() - os.path.getmtime(path) < 120, "camera log is being written (%s)" % path)
    else:
        j = journal(time.time() - 24 * 3600)
        line(bool(j), "camera log readable from the %s service (journalctl)" % UNIT)
    line(db_max() is not None, "VIGIL's alert database is readable (%s)" % DB)
    try:
        urllib.request.urlopen("http://localhost:5001/health", timeout=3).read()
        line(True, "VIGIL server is answering")
    except Exception:
        line(False, "VIGIL server is answering (http://localhost:5001/health)")
    lab_flag(True)
    line(os.path.exists(LAB_FLAG), "lab mode can be switched on (phones stay quiet during trials)")
    lab_flag(False)
    try:
        d = json.load(open("/dev/shm/vigil_in_view.json"))
        line(time.time() - float(d.get("t", 0)) < 5, "camera is analysing frames right now")
    except Exception:
        line(False, "camera is analysing frames right now (no /dev/shm/vigil_in_view.json)")
    os.makedirs(PROBES, exist_ok=True)
    name = "preflight_%d" % int(time.time())
    with open(FLAG, "w") as f:
        f.write(name)
    target = os.path.join(PROBES, name + ".json")
    for _ in range(8):
        if os.path.exists(target):
            break
        time.sleep(0.5)
    saved = os.path.exists(target)
    line(saved, "recording a trial works (stand in view for this check)")
    if saved:
        j = json.load(open(target))
        n = max((len(v) for v in (j.get("tracks") or {}).values()), default=0)
        line(n > 0, "the recording has stick figures in it (%d frames)" % n)
        line(bool(j.get("shape")), "the recording knows the picture size")
        line(True, "bed and couch zones in the recording: %d" % len(j.get("zones") or []))
        os.remove(target)
    ts = tegra_sample()                                # FALL_LAB_V2: information only, never blocks the lab
    if ts:
        print("  [info] Jetson GPU %s C, CPU %s C%s" % (ts.get("gpu_c", "?"), ts.get("cpu_c", "?"),
                                                    ", clocks held back (throttling)" if ts.get("throttled") else ""))
    print("\nReady for the fall lab." if ok else "\nFix the items marked FIX first.")
    return ok


def tegra_sample():
    """One line of tegrastats: GPU temperature and whether clocks are being held back (FALL_LAB_V2)."""
    import re
    try:
        p = subprocess.Popen(["tegrastats", "--interval", "1000"], stdout=subprocess.PIPE, text=True)
        line = p.stdout.readline()
        p.kill()
    except OSError:
        return {}
    out = {}
    m = re.search(r"GPU@([\d.]+)C", line) or re.search(r"gpu@([\d.]+)C", line)
    if m:
        out["gpu_c"] = float(m.group(1))
    m = re.search(r"CPU@([\d.]+)C", line) or re.search(r"cpu@([\d.]+)C", line)
    if m:
        out["cpu_c"] = float(m.group(1))
    out["throttled"] = "throttl" in line.lower() or "oc_" in line.lower()
    return out


def soak(minutes):
    """FALL_LAB_V2: ordinary life for N minutes with lab mode on. Every fall alert in that time is a false
    alarm; reported per hour, with the Jetson's temperature and frames analysed per second."""
    os.makedirs(PROBES, exist_ok=True)
    import atexit
    atexit.register(lab_flag, False)
    start_id, t0, samples = db_max(), time.time(), []
    if start_id is None:
        sys.exit("Cannot read VIGIL's database at %s." % DB)
    print("Soak test: live normally for %d minutes (nobody falls). Lab mode keeps phones quiet. Ctrl-C ends early.\n" % minutes)
    try:
        while time.time() - t0 < minutes * 60:
            lab_flag(True)
            s_ = {"t": round(time.time() - t0)}
            s_.update(tegra_sample())
            try:
                d = json.load(open("/dev/shm/vigil_in_view.json"))
                s_["analysing"] = time.time() - float(d.get("t", 0)) < 5
            except Exception:
                s_["analysing"] = False
            samples.append(s_)
            n = len(db_fall_rows(start_id))
            sys.stdout.write("\r  %3d min  false alerts so far %d  GPU %s C  analysing %s   " % (
                s_["t"] // 60, n, s_.get("gpu_c", "?"), "yes" if s_["analysing"] else "NO"))
            sys.stdout.flush()
            time.sleep(60)
    except KeyboardInterrupt:
        pass
    finally:
        lab_flag(False)
    hours = max((time.time() - t0) / 3600.0, 1e-6)
    rows = db_fall_rows(start_id)
    res = {"minutes": round(hours * 60, 1), "false_alerts": len(rows), "per_hour": round(len(rows) / hours, 2),
           "alerts": [list(r) for r in rows], "max_gpu_c": max((x.get("gpu_c", 0) for x in samples), default=None),
           "throttled_samples": sum(1 for x in samples if x.get("throttled")),
           "not_analysing_samples": sum(1 for x in samples if not x.get("analysing")), "samples": samples}
    with open(os.path.join(PROBES, "soak_results.json"), "w") as f:
        json.dump(res, f, indent=1)
    print("\n\nFalse alerts %d in %.0f min (%.2f per hour). Hottest GPU %s C. Throttled in %d of %d checks. "
          "Not analysing in %d checks." % (len(rows), res["minutes"], res["per_hour"], res["max_gpu_c"],
                                           res["throttled_samples"], len(samples), res["not_analysing_samples"]))
    day = os.path.join(PROBES, "lab_results.json")
    pack(json.load(open(day)) if os.path.exists(day) else [])


def score_line(results):
    f_ = [r for r in results if r["is_fall"]]; a_ = [r for r in results if not r["is_fall"]]
    print("\nFalls caught %d/%d   ordinary activity left alone %d/%d" % (
        sum(r["alerted"] for r in f_), len(f_), sum(not r["alerted"] for r in a_), len(a_)))
    ft = [r["first_alert_s"] for r in f_ if r.get("first_alert_s") is not None]
    if ft:
        print("Time to first alert: median %.0f s, slowest %.0f s.  Duplicate alerts: %d" % (
            sorted(ft)[len(ft) // 2], max(ft), sum(r.get("duplicates", 0) for r in results)))


def main():
    if "--check" in sys.argv:
        sys.exit(0 if preflight() else 1)
    if "--soak" in sys.argv:
        i = sys.argv.index("--soak")
        soak(int(sys.argv[i + 1]) if i + 1 < len(sys.argv) and sys.argv[i + 1].isdigit() else 120)
        return
    if "--compare" in sys.argv:                        # the model comparison again, on clips already recorded
        part = "night" if "--night" in sys.argv else "day"
        compare_after(part)
        name = "lab_results_quick%s.json" % ("_night" if part == "night" else "")
        path = os.path.join(PROBES, name)
        pack(json.load(open(path)) if os.path.exists(path) else [], name)
        return
    global TRIALS
    night, fast = "--night" in sys.argv, "--quick" in sys.argv
    tag = "_redo" if "--redo" in sys.argv else ""
    if fast and tag:                                       # REDO_V1: only what went wrong last time
        wrong = failed_labels(night)
        TRIALS = [t for t in TRIALS if t[0] in wrong]
        if not TRIALS:
            sys.exit("Nothing to repeat: the last short lab had no wrong results.")
    elif fast and night:
        TRIALS = [t for t in TRIALS if t[0] in QUICK_NIGHT]
    if fast:
        TRIALS = [(l, f, "Start OUT of the camera's view, walk in at the beep, then walk back and forth." if l == "walk" else h, s_)
                  for l, f, h, s_ in TRIALS]
    if "--two-people" in sys.argv:
        TRIALS = TRIALS + [TWO_PEOPLE]
    if night:                                          # every label gets _night so the scores stay apart
        TRIALS = [(l + "_night", f, "LIGHTS OFF (the camera's night vision on). " + h, s_) for l, f, h, s_ in TRIALS]
    os.makedirs(PROBES, exist_ok=True)
    if db_max() is None:
        print("Cannot read VIGIL's database at %s. Set VIGIL_JETSON_DIR." % DB)
        sys.exit(1)
    print(__doc__)
    print("Lab mode is ON while this runs: falls are recorded as lab tests, nobody's phone rings.\n")
    clip = None
    if "--video" in sys.argv or fast:
        url = camera_url()
        clip = Clip(url) if url else None
        if clip is None or not clip.ok:
            print("Could not open the camera for video clips; continuing without them.\n")
            clip = None
        else:
            os.makedirs(os.path.join(PROBES, "videos"), exist_ok=True)
            print("Saving a video clip of each trial in fall_probes/videos/ (kept on the Jetson).\n")
    if fast:
        import atexit
        import identity_lab as ident
        atexit.register(lab_flag, False)
        people = ident.names()
        who = ident.ask_who(people)[0] if people else ""
        print("\nOne beep = start, two beeps = stop. Turn the laptop's sound up. Keep the camera's view to yourself.")
        input("Press Enter when the mattress is down and a chair is beside it. The first trial starts 12 s later...")
        name = "lab_results_quick%s%s.json" % ("_night" if night else "", tag)
        try:
            results, name = quick(TRIALS, night, clip, who, tag)
        except KeyboardInterrupt:
            print("\nStopped. The same command carries on from here.")
            lab_flag(False)
            done = os.path.join(PROBES, name)
            results = json.load(open(done)) if os.path.exists(done) else []
            if clip:
                clip.stop()
                drop_half_clip(getattr(clip, "path", None), results)
            pack(results, name)
            return
        lab_flag(False)
        score_line(results)
        pack(results, name)                                # packed before the comparison too: nothing waits on it
        if clip:
            for part in (("night", "day") if night else ("day",)):   # COMPARE_APART_V1: finished models are not redone
                compare_after(part)
                pack(results, name)
            pack(results, name)
        return
    # LAB_RESUME_V1: results are saved after every trial; a dropped connection loses nothing
    saved = os.path.join(PROBES, "lab_results_night.json" if night else "lab_results.json")
    results, start = [], 1
    try:
        prev = json.load(open(saved))
        if prev and len(prev) < len(TRIALS) and input("Continue the last run from trial %d? (Y/n) " % (len(prev) + 1)).lower() != "n":
            results, start = prev, len(prev) + 1
    except Exception:
        pass
    if not results and os.path.exists(saved):          # KEEP_RUNS_V1: a new run never replaces an older run's scores
        os.replace(saved, "%s_%s.json" % (saved[:-5], time.strftime("%m%d_%H%M%S")))
    import atexit
    atexit.register(lab_flag, False)          # never leave phones silenced after the lab
    input("Press Enter when the room is clear, the mattress is down and you are ready...")
    stamp = time.strftime("%m%d%H%M")
    try:
        for i, (label, is_fall, how, secs) in enumerate(TRIALS, 1):
            if i < start:
                continue
            print("\n[%d/%d] %s%s" % (i, len(TRIALS), "FALL: " if is_fall else "", how))
            input("    Press Enter, then start within 3 seconds...")
            results.append(one_trial(i, label, is_fall, secs, clip, stamp))
            json.dump(results, open(saved, "w"), indent=1)
            if i < len(TRIALS):
                countdown(GAP_S, "stand up and rest")
    except KeyboardInterrupt:
        print("\nStopped early.")
    finally:
        lab_flag(False)
    score_line(results)
    pack(results, os.path.basename(saved))


if __name__ == "__main__":
    main()
