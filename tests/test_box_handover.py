"""HANDOVER_V1: moving a camera that is already sending from its own box to a shared one, and back.

Two real box programs run as separate processes against the real gateway over HTTP. The stand-in for ffmpeg
behaves like the video server: a new sender for a camera knocks the old one off. Before the fix the two boxes
knocked each other off again and again. Takes about four minutes."""
import hashlib
import json
import os
import signal
import subprocess
import sys
import tempfile
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
TMP = tempfile.mkdtemp()
PORT = 8097

BOX = r'''
import os, sys, threading, urllib.request
sys.path.insert(0, %(relay)r)
import vigil_relay as vr
me, tmp = sys.argv[1], sys.argv[2]
env = {"VIGIL_CAMERA_ID": me, "VIGIL_CLOUD_HOST": "cloud", "VIGIL_STREAM_USER": "u", "VIGIL_STREAM_PASS": "sp-" + me,
       "VIGIL_SRT_PASSPHRASE": "s", "VIGIL_TAPO_USER": "vigilcam", "VIGIL_TAPO_PASS": "CODE%%sXX" %% me[-2:]}
vr.load_env = lambda: dict(env)
vr.find_camera = lambda cfg: ("10.0.0." + cfg["VIGIL_CAMERA_ID"][-1], {})
vr.internet_ok = lambda cfg: True
vr.wifi_info = lambda: ("LalsT", -45)
vr.EXTRA_CHECK_S = 0.5
vr.ffmpeg_cmd = lambda cfg, ip, mode: [sys.executable, tmp + "/ff.py", tmp, cfg["VIGIL_CAMERA_ID"], me]
real = urllib.request.urlopen
def urlopen(req, **k):
    req.full_url = req.full_url.replace("https://cloud", "http://127.0.0.1:%(port)d")
    return real(req, **k)
urllib.request.urlopen = urlopen
vr.main()
''' % {"relay": os.path.join(HERE, "..", "relay"), "port": PORT}
FF = r'''
import os, sys, time
tmp, cam, box = sys.argv[1:]
lock, mine = "%s/on_%s" % (tmp, cam), "%s %d" % (box, os.getpid())
open(lock + ".t%d" % os.getpid(), "w").write(mine); os.replace(lock + ".t%d" % os.getpid(), lock)
open(tmp + "/log", "a").write("%.1f %s %s\n" % (time.time(), cam, box))
n = 0
while open(lock).read() == mine:
    n += 1; print("total_size=%d" % n, flush=True); time.sleep(0.2)
sys.exit(1)
'''


def main():
    def cam(c):
        return {"id": c, "name": c, "home": "H", "api_key": "k", "ntfy_topic": "", "setup_code": "CODE%sXX" % c[-2:],
                "internal_url": "http://127.0.0.1:1", "relay_key_sha256": hashlib.sha256(("sp-" + c).encode()).hexdigest(),
                "stream": {"stream_user": "u", "stream_pass": "sp-" + c, "srt_passphrase": "s", "rtmp": "rtmp://x/" + c}}
    os.makedirs(TMP + "/config")
    json.dump({"sites": [cam("home01"), cam("home02")]}, open(TMP + "/config/sites.json", "w"))
    open(TMP + "/box.py", "w").write(BOX)
    open(TMP + "/ff.py", "w").write(FF)
    os.environ.update(VIGIL_CONFIG=TMP + "/config", VIGIL_DATA=TMP + "/data", VIGIL_WATCHDOG="0")
    sys.path.insert(0, os.path.join(HERE, "..", "cloud", "gateway"))
    import gateway as gw
    from werkzeug.serving import make_server
    import logging
    logging.getLogger("werkzeug").setLevel(logging.ERROR)
    threading.Thread(target=make_server("127.0.0.1", PORT, gw.app, threaded=True).serve_forever, daemon=True).start()
    C = gw.app.test_client()
    h = {"X-VIGIL-Key": C.post("/auth/signup", json={"email": "a@example.com", "password": "good password", "name": "A"}).json["token"]}
    for c in ("home01", "home02"):
        assert C.post("/auth/claim", json={"code": "CODE%sXX" % c[-2:]}, headers=h).status_code == 200
    procs = {}

    def start(b):
        procs[b] = subprocess.Popen([sys.executable, TMP + "/box.py", b, TMP], start_new_session=True,
                                    env=dict(os.environ, VIGIL_RELAY_STATE=TMP + "/state-" + b))

    def stop(b):
        os.killpg(procs.pop(b).pid, signal.SIGKILL)

    def starts(c):
        return [ln.split()[2] for ln in open(TMP + "/log").read().splitlines() if ln.split()[1] == c]

    def on(c):
        try:
            box, pid = open(TMP + "/on_" + c).read().split()
            os.kill(int(pid), 0)
            return box
        except (OSError, ValueError):
            return None

    def state(c):
        return C.get("/auth/site/%s/relay" % c, headers=h).json["state"]

    def steady(c, box, within, hold=20):
        """box becomes c's sender within the time and nothing changes for hold seconds."""
        end = time.time() + within
        while time.time() < end:
            if on(c) == box and state(c) == "sending":
                n = len(starts(c))
                time.sleep(hold)
                if on(c) == box and len(starts(c)) == n and state(c) == "sending":
                    return True
            time.sleep(0.3)
        return False
    try:
        start("home01"), start("home02")
        assert steady("home01", "home01", 30, 3) and steady("home02", "home02", 30, 3)
        n1, n2 = len(starts("home01")), len(starts("home02"))
        r = C.post("/auth/site/home02/relay/box", json={"box": "home01"}, headers=h)
        assert r.status_code == 200, r.json
        ok = steady("home02", "home01", 60, 50)      # a handover counts as good after 45 s of video
        assert ok, "the two boxes fought over the camera: %s" % starts("home02")[n2:]
        assert starts("home02")[n2:] == ["home01"], starts("home02")[n2:]      # one clean change, no fight
        assert len(starts("home01")) == n1                                    # the box's own camera never noticed
        print("ok moved to the shared box")
        stop("home01")                                                        # the shared box loses power
        assert steady("home02", "home02", 90, 5), starts("home02")
        print("ok its own box took over")
        n2 = len(starts("home02"))
        start("home01")                                                       # power is back
        assert steady("home02", "home01", 60) and starts("home02")[n2:] == ["home01"], starts("home02")[n2:]
        assert steady("home01", "home01", 30, 1)
        print("ok back on the shared box")
        n2 = len(starts("home02"))
        C.post("/auth/site/home02/relay/box", json={"box": ""}, headers=h)
        assert steady("home02", "home02", 60, 10) and starts("home02")[n2:] == ["home02"], starts("home02")[n2:]
        print("ok back on its own box")
    finally:
        for b in list(procs):
            stop(b)


if __name__ == "__main__":
    main()
