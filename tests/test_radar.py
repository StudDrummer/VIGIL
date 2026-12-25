"""RADAR_V1: the bathroom radar's driver, guided test, report and live reporting, against a pretend sensor
that speaks the real wire format (relay/radar/radar_sim.py)."""
import http.server
import io
import json
import os
import random
import signal
import subprocess
import sys
import tempfile
import threading
import time
from contextlib import redirect_stdout

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
RADAR = os.path.join(ROOT, "relay", "radar")
os.environ["VIGIL_RADAR_START_S"] = "0.4"
TMP = tempfile.mkdtemp()
os.environ["VIGIL_RADAR_DIR"] = TMP
sys.path.insert(0, RADAR)
import radar_sim  # noqa: E402
import vigil_radar as vr  # noqa: E402

vr.POLL_S = 0.03
vr.SILENT_S = 0.6


def run(argv, answers=()):
    """The command with typed answers. Returns (exit code, what it printed, what it asked)."""
    left, asked = list(answers), []

    def ask(q):
        asked.append(q)
        if not left:
            raise vr.Gone()
        a = left.pop(0)
        return a() if callable(a) else a
    old, vr.ask_person = vr.ask_person, ask
    hup = signal.getsignal(signal.SIGHUP)
    out = io.StringIO()
    try:
        with redirect_stdout(out):
            code = vr.main(argv)
    finally:
        vr.ask_person = old
        signal.signal(signal.SIGHUP, hup)
    return code, out.getvalue(), asked


def test_frames_match_the_makers():
    # the fixed message in DFRobot's own library for "switch mode": 53 59 02 08 00 01 mode sum 54 43
    f = vr.frame(0x02, 0x08, b"\x01")
    assert f == bytes([0x53, 0x59, 2, 8, 0, 1, 1, (0x53 + 0x59 + 2 + 8 + 0 + 1 + 1) & 0xFF, 0x54, 0x43]), f.hex()
    assert vr.frame(0x06, 0x02, (270).to_bytes(2, "big"))[6:8] == b"\x01\x0e"


def test_parser_never_loses_a_good_frame():
    good = [(0x83, 0x81, b"\x01"), (0x80, 0x03, b"\x53"), (0x80, 0x84, b"\x53\x59"), (0x06, 0x82, b"\x00\xf4"), (0x01, 0x01, b"\x54\x43")]
    rng = random.Random(4)
    wire, want = b"", []
    for i in range(400):
        c, k, d = good[i % len(good)]
        want.append((c, k, d))
        # noise with no chance of starting a longer message of its own, then a cut-off frame
        wire += bytes(rng.randrange(0x60, 0xFF) for _ in range(rng.randrange(4))) + vr.frame(c, k, d)
        if i % 7 == 0:
            wire += b"\x53"
    p, got, i = vr.Parser(), [], 0
    while i < len(wire):                       # arrives in pieces of any size
        n = rng.randrange(1, 9)
        got += p.feed(wire[i:i + n])
        i += n
    assert got == want, (len(got), len(want))
    # a damaged frame straight in front of a good one
    f = bytearray(vr.frame(0x83, 0x81, b"\x01"))
    f[6] ^= 4
    p = vr.Parser()
    assert p.feed(bytes(f) + vr.frame(0x83, 0x81, b"\x00")) == [(0x83, 0x81, b"\x00")] and p.bad >= 1
    # a length nobody would send cannot make it wait forever
    p = vr.Parser()
    assert p.feed(b"\x53\x59\x80\x81\xff\xff" + vr.frame(0x80, 0x81, b"\x01")) == [(0x80, 0x81, b"\x01")]


def test_setup_is_written_once_and_checked():
    s = radar_sim.start()
    r = vr.Radar(vr.Port(s.path))
    assert r.alive(3)
    got = r.configure({"height_cm": 231})
    assert (got["mode"], got["height_cm"], got["fall_s"], got["sensitivity"]) == (1, 231, 5, 3), got
    assert s.restarts == 1 and sorted(s.writes) == sorted(vr.SET)
    assert s.active["height_cm"] == 231                    # in force, not only saved
    r.configure({"height_cm": 231})
    assert s.restarts == 1 and len(s.writes) == len(vr.SET), "nothing to change: nothing written"
    s.refuse_settings = True
    try:
        r.configure({"height_cm": 250})
        assert False, "settings the radar did not keep must be an error"
    except vr.RadarError as e:
        assert "height_cm" in str(e)
    r.port.close(); s.stop()


def test_wiring_problems_are_named():
    for kw, word in (({"unplugged": True}, "Nothing at all"), ({"echo": True}, "touch each other")):
        s = radar_sim.start()
        for k, v in kw.items():
            setattr(s, k, v)
        old = vr.Radar.alive
        vr.Radar.alive = lambda self, patience=None: old(self, 0.1)
        code, out, _ = run(["check", "--port", s.path])
        vr.Radar.alive = old
        assert code == 1 and word in out, out
        s.stop()
    s = radar_sim.start()
    code, out, _ = run(["check", "--port", s.path, "--height", "244", "--seconds", "2"])
    assert code == 0 and "fall detection, 244 cm" in out and "readings arrive" in out, out
    a = vr.Port(s.path)                                    # two programs on one radar: refused, in words
    code, out, _ = run(["check", "--port", s.path])
    assert code == 1 and "Another program" in out, out
    a.close(); s.stop()
    code, out, _ = run(["check", "--port", "/dev/no-such-port"])
    assert code == 1 and "radar_setup.sh" in out


def test_asleep_mode_is_noticed():
    s = radar_sim.start(mode=2)
    code, out, _ = run(["check", "--port", s.path, "--seconds", "1"])
    assert code == 1 and "wired correctly" in out and "check --height" in out, out
    s.stop()


FAST = ["--empty-min", "0.02", "--move-s", "0.5", "--fall-window-s", "0.8", "--count-s", "0", "--leave-s", "0", "--clear-s", "1.5", "--height", "244"]


def later(s, wait, **kw):
    threading.Timer(wait, lambda: s.set(**kw)).start()
    return ""


def test_guided_test_counts_right():
    s = radar_sim.start()
    ok = ""
    clear = lambda: later(s, 0, fall=0)
    code, out, asked = run(["test", "--port", s.path, "--place", "Upstairs Bath!", "--water", "off", "--moves", "2", "--drops", "3"] + FAST, [
        lambda: "",                                        # empty room: nothing happens
        lambda: "", ok,                                    # movement 1: no alarm
        lambda: later(s, 0.2, fall=1), ok,                 # movement 2: a false alarm
        lambda: (clear(), later(s, 0.3, fall=1))[1], ok,   # drop 1: detected
        lambda: clear(), ok,                               # drop 2: missed
        lambda: later(s, 0.2, fall=1), "it missed the mat",   # drop 3: done wrong, so again
        lambda: clear(), ok])                              # drop 3 again: missed
    assert code == 0 and "All 6 trials done" in out, out
    # the person says whether it was done properly before seeing the result
    i = out.index("Trial 4 of 6")
    assert "DETECTED" in out[i:] and "Written down with your note" in out, out
    row = vr.summarize(False)[0]
    assert (row["drops"], row["drops_detected"], row["moves"], row["moves_false"], row["empty_alarms"], row["redone"]) == (3, 1, 2, 1, 0, 1), row
    assert 0.1 <= row["drop_median_s"] <= 0.7, row
    assert row["place"] == "Upstairs Bath!" and row["moves_named"] == [vr.MOVES[1]]
    csvf = open(os.path.join(TMP, "all_trials.csv")).read()
    assert csvf.count("Upstairs Bath!") == 7 and "it missed the mat" in csvf        # the redone trial is kept, not hidden
    s.stop()


def test_short_test():
    """SHORT_TEST_V1: one ordinary shower's worth of water. A found drop ends early; a miss still gets its whole window."""
    s = radar_sim.start()
    old = dict(vr.SHORT)
    vr.SHORT.update(empty={"off": 0.01, "on": 0.01}, move_s=0.4, fall_window_s=1.5, after_s=0.2, count_s=0, leave_s=0)
    clear = lambda: later(s, 0, fall=0)
    cmd = ["test", "--port", s.path, "--place", "short", "--water", "on", "--height", "244", "--quick"]
    try:
        code, out, _ = run(cmd, [""] + ["", ""] * 5 + [lambda: (clear(), later(s, 0.3, fall=1))[1], "", clear, ""])
        assert "Stopped after 8 of 14" in out, out                          # empty, 5 movements, 2 drops, then the Wi-Fi went
        # it carries on as a short test, and never mixes with a long one of the same room
        code, out, _ = run([x for x in cmd if x != "--quick"], [])
        assert "New test" in out, out
        code, out, _ = run(cmd, ["", ""] * 6)
        assert "8 of 14 done" in out and "All 14 trials done" in out, out
    finally:
        vr.SHORT.clear(); vr.SHORT.update(old)
    got = [x for x in vr.sessions(False) if x["place"] == "short" and x.get("quick")]
    assert len(got) == 1, got
    drops = [t for t in got[0]["trials"] if t["kind"] == "drop"]
    assert [bool(t["alarms"]) for t in drops[:2]] == [True, False], drops[:2]
    assert drops[0]["recorded_s"] < 1.2 and drops[1]["recorded_s"] >= 1.4, drops[:2]
    s.stop()


def test_short_test_water_time():
    """The promise in the guide: the shower runs about as long as one shower, even if every drop is missed."""
    q = vr.SHORT
    wet = q["leave_s"] + q["empty"]["on"] * 60 + q["moves"] * (q["count_s"] + q["move_s"]) + q["drops"] * (q["count_s"] + q["fall_window_s"])
    assert wet <= 9.5 * 60, wet
    assert q["moves"] >= 5 and q["drops"] >= 5 and q["empty"]["on"] * 60 >= 45      # what ROOM_MAP_V1 needs


def test_stop_and_carry_on():
    s = radar_sim.start()
    cmd = ["test", "--port", s.path, "--place", "hall", "--water", "on", "--moves", "1", "--drops", "2"] + FAST
    code, out, _ = run(cmd, ["", "", ""])                  # empty room and one movement, then the Wi-Fi drops
    assert "Stopped after 2 of 4" in out, out
    folder = [x for x in vr.sessions(False) if x["place"] == "hall"][0]["folder"]
    with open(os.path.join(TMP, folder, "trials.jsonl"), "a") as f:
        f.write('{"n": 3, "kind": "dr')                    # a plug pulled in the middle of a write
    # the wrong height is a different test, never mixed into this one
    code, out, _ = run([x if x != "244" else "250" for x in cmd], [])
    assert "New test" in out
    code, out, _ = run(cmd, ["", "", "", ""])
    assert "Carrying on" in out and "2 of 4 done" in out and "All 4 trials done" in out, out
    rows = [r for r in vr.summarize(False) if r["place"] == "hall"]
    assert len(rows) == 2 and [r["drops"] for r in rows if r["height_cm"] == 244] == [2], rows
    s.stop()


def test_a_silent_radar_never_counts_as_a_miss():
    s = radar_sim.start()

    fast = list(FAST)
    fast[fast.index("--fall-window-s") + 1] = "7"
    old, vr.SILENT_S = vr.SILENT_S, 0.2
    try:
        # 5 s of silence is the smallest that spoils a trial
        def long_pull():
            s.unplugged = True
            threading.Timer(6.2, lambda: setattr(s, "unplugged", False)).start()
            return ""
        started = {}

        def go():
            threading.Timer(0.4, long_pull).start()
            started["t"] = time.time()
            return ""
        code, out, _ = run(["test", "--port", s.path, "--place", "gap", "--water", "off", "--moves", "0", "--drops", "1"] +
                           ["--empty-min", "0"] + fast[2:], [go])
    finally:
        vr.SILENT_S = old
    row = [r for r in vr.summarize(False) if r["place"] == "gap"][0]
    assert "does not count" in out and row["drops"] == 0 and row["redone"] == 1, (out, row)
    s.stop()


def test_safety_and_bad_input():
    code, out, _ = run(["test", "--place", "x", "--water", "on", "--mat-falls", "3", "--height", "244"])
    assert code == 1 and "dry room" in out
    for bad in ("30", "8"):
        try:
            with redirect_stdout(io.StringIO()):
                old, sys.stderr = sys.stderr, io.StringIO()
                vr.main(["test", "--place", "x", "--water", "off", "--height", bad])
            assert False
        except SystemExit:
            msg = sys.stderr.getvalue()
        finally:
            sys.stderr = old
        assert "centimeters" in msg


def test_wilson():
    lo, hi = vr.wilson(10, 10)
    assert 0.71 < lo < 0.73 and hi == 1.0                  # 10 of 10 is not proof of 100%
    lo, hi = vr.wilson(0, 10)
    assert lo == 0.0 and 0.27 < hi < 0.29
    assert vr.wilson(0, 0) is None


def test_simulated_is_never_mixed_in():
    env = dict(os.environ, VIGIL_RADAR_START_S="0.4")
    p = subprocess.run([sys.executable, os.path.join(RADAR, "vigil_radar.py"), "test", "--sim", "--place", "demo", "--water", "off",
                        "--moves", "0", "--drops", "1"] + FAST, input="\n\n\n", capture_output=True, text=True, env=env, timeout=90)
    assert p.returncode == 0 and "SIMULATED" in p.stdout and "NOT REAL DATA" in p.stdout, p.stdout + p.stderr
    assert not [r for r in vr.summarize(False) if r["place"] == "demo"]
    assert [r for r in vr.summarize(True) if r["place"] == "demo"]


class Cloud:
    """VIGIL Cloud's sensor address: remembers what arrived, can be made to fail."""
    def __init__(self):
        me = self
        self.got, self.fail = [], False

        class H(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):
                b = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                if not me.fail:
                    me.got.append(dict(b, path=self.path, key=self.headers["X-Relay-Key"]))
                self.send_response(502 if me.fail else 200)
                self.end_headers()
                self.wfile.write(b"{}")
        self.srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.url = "http://127.0.0.1:%d/relay/home02/sensor" % self.srv.server_port

    def events(self):
        return [g["event"] for g in self.got if g["event"] != "heartbeat"]


def until(f, s=8.0):
    end = time.time() + s
    while time.time() < end:
        if f():
            return True
        time.sleep(0.03)
    return False


def live(s, cloud, state):
    cfg = {"VIGIL_CLOUD_HOST": "x", "VIGIL_CAMERA_ID": "home02", "VIGIL_STREAM_PASS": "k"}
    rep = vr.Reporter(cfg, "bathroom-1", "Bathroom", state)
    assert rep.url == "https://x/relay/home02/sensor"
    rep.url = cloud.url
    args = vr.parser().parse_args(["live", "--height", "244", "--port", s.path])
    flag = {"stop": False}
    t = threading.Thread(target=vr.live_loop, args=(args, rep, lambda: flag["stop"]), daemon=True)
    t.start()
    return rep, flag, t


def test_live_reports_every_fall():
    s, cloud, state = radar_sim.start(), Cloud(), tempfile.mkdtemp()
    out = io.StringIO()
    with redirect_stdout(out):
        rep, flag, t = live(s, cloud, state)
        assert until(lambda: any(g["event"] == "heartbeat" for g in cloud.got)), "no heartbeat"
        s.set(fall=1)
        assert until(lambda: cloud.events() == ["fall"]), cloud.got
        assert cloud.got[-1]["room"] == "Bathroom" and cloud.got[-1]["key"] == "k" and cloud.got[-1]["path"].endswith("/home02/sensor")
        s.set(fall=0)
        assert until(lambda: cloud.events() == ["fall", "clear"]), cloud.got
        # the internet is down when somebody falls: kept on the card, sent when it is back, in order
        cloud.fail = True
        s.set(fall=1)
        assert until(lambda: [e["event"] for e in json.load(open(os.path.join(state, "radar_unsent.json")))] == ["fall"])
        time.sleep(0.4)
        s.set(fall=0)
        time.sleep(0.4)
        cloud.fail = False
        assert until(lambda: cloud.events() == ["fall", "clear", "fall", "clear"], 12), cloud.got
        # the power dips and the radar wakes up in its other mode: put back by itself, and it still sees falls
        vr.MODE_CHECK_S, old = 0.5, vr.MODE_CHECK_S
        s.power_cut(mode=2)
        assert until(lambda: s.active["mode"] == 1, 25), "never put back in fall detection"
        s.set(fall=1)
        assert until(lambda: cloud.events().count("fall") == 3, 15), cloud.got
        vr.MODE_CHECK_S = old
        flag["stop"] = True
        t.join(5)
    # a fall that was waiting when the box lost power is sent after the restart
    with open(os.path.join(state, "radar_unsent.json"), "w") as f:
        json.dump([{"event": "fall", "at": "2026-12-27 10:00:00"}], f)
    r2 = vr.Reporter({"VIGIL_CLOUD_HOST": "x", "VIGIL_CAMERA_ID": "home02", "VIGIL_STREAM_PASS": "k"}, "bathroom-1", "Bathroom", state)
    r2.url = cloud.url
    n = cloud.events().count("fall")
    with redirect_stdout(out):
        assert r2.send() is True
    assert cloud.events().count("fall") == n + 1 and json.load(open(os.path.join(state, "radar_unsent.json"))) == []
    s.stop()


def test_a_dead_radar_stops_its_heartbeat():
    s, cloud, state = radar_sim.start(), Cloud(), tempfile.mkdtemp()
    old, vr.HEARTBEAT_S = vr.HEARTBEAT_S, 0.3
    with redirect_stdout(io.StringIO()):
        rep, flag, t = live(s, cloud, state)
        assert until(lambda: len(cloud.got) >= 2)
        s.unplugged = True
        time.sleep(1.5)
        n = len(cloud.got)
        time.sleep(1.2)
        assert len(cloud.got) == n, "says it works while it does not"
        flag["stop"] = True
        t.join(5)
    vr.HEARTBEAT_S = old
    s.stop()


def test_falls_survive_a_race_with_the_sender():
    """Adding while the sender is in the middle of a slow request must never throw a fall away."""
    rep = vr.Reporter({"VIGIL_CLOUD_HOST": "x", "VIGIL_CAMERA_ID": "c", "VIGIL_STREAM_PASS": "k"}, "b", "Bathroom", tempfile.mkdtemp())
    sent = []

    def slow(e):
        time.sleep(0.05)
        sent.append(e["event"])
        return True
    rep.post = slow
    with redirect_stdout(io.StringIO()):
        rep.add("heartbeat")
        t = threading.Thread(target=rep.send)
        t.start()
        time.sleep(0.02)
        rep.add("fall")
        t.join()
        rep.send()
    assert sent == ["heartbeat", "fall"], sent


def test_noise_on_the_wire():
    s = radar_sim.start()
    s.noise, s.junk = 0.15, b"\x00\x53\xff"
    r = vr.Radar(vr.Port(s.path))
    assert r.alive(5)
    r.configure({"height_cm": 244})
    falls = []
    r.on_change = lambda n, o, v, t: falls.append(v) if n == "fall" else None
    end = time.time() + 1
    while time.time() < end:
        r.step()
    assert falls in ([], [0]) and r.parser.bad > 0, falls   # damage is never read as a fall
    s.set(fall=1)
    end = time.time() + 1
    while time.time() < end:
        r.step()
    assert falls[-1] == 1
    r.port.close(); s.stop()


if __name__ == "__main__":
    for name, f in sorted(globals().items()):
        if name.startswith("test_") and callable(f):
            t0 = time.time()
            f()
            print("ok  %s (%.1f s)" % (name, time.time() - t0), flush=True)
