"""BUILD_PAUSE_V1: the camera may be paused to build a model, and always comes back."""
import os, subprocess, sys, tempfile
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "tools"))
import switch_model as sm

sm.BASE = tempfile.mkdtemp()
ENG = os.path.join(sm.BASE, "m.engine")
log, bad = [], 0


def go(pause=True, timer=0, builds=True, raises=None):
    log.clear()

    def call(cmd, *a, **k):
        log.append(" ".join(cmd))
        if "systemd-run" in cmd:
            return timer
        if cmd[0] == "bash":
            return work(cmd)
        return 0

    def work(cmd, **k):
        log.append("build")
        if raises:
            raise raises
        if builds:
            open(ENG, "w").write("new")
        return 0
    sm.subprocess = type("S", (), dict(call=staticmethod(call), run=staticmethod(work), TimeoutExpired=subprocess.TimeoutExpired))
    try:
        return sm.build("m", pause)
    except KeyboardInterrupt:
        return "stopped"


def check(name, ok):
    global bad
    print(("PASS  " if ok else "FAIL  ") + name + ("" if ok else "   " + str(log)))
    bad += not ok


order = lambda: [next(i for i, l in enumerate(log) if w in l) for w in ("systemd-run", " stop ", "build", " start vigil") if any(w in l for l in log)]
last = lambda: log[-1] == "sudo systemctl start vigil-camera.service"
check("built without a pause: the camera is never stopped", go(pause=False) and not any(" stop " in l for l in log))
open(ENG, "w").write("old")
check("the timer first, then off, build, on again", go() and last() and log[0].count("--on-active") and " stop " in log[1])
check("the earlier build is replaced", open(ENG).read() == "new")
open(ENG, "w").write("old")
check("a failed build: camera on, the earlier build kept", go(builds=False) and last() and open(ENG).read() == "old")
check("stopped by hand or a closed window: camera on", go(raises=KeyboardInterrupt()) == "stopped" and last())
check("takes too long: camera on", go(raises=subprocess.TimeoutExpired("x", 1)) and last())
check("no timer: the camera is never stopped", go(timer=1) and not any(" stop " in l for l in log))
sys.exit(bad)
