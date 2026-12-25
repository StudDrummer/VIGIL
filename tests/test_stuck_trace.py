"""STUCK_TRACE_V1 and LOG_LOGIN_V1: a frozen camera program writes down where it is stuck, once per freeze, and
the camera's login never reaches the log."""
import os
import subprocess
import sys
import types

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "jetson-backend"))
sys.modules.setdefault("ultralytics", types.SimpleNamespace(YOLO=object))
import activity_monitor as am  # noqa: E402

assert am._no_login("rtsp://user:p@ss@10.0.0.5:554/stream1") == "rtsp://10.0.0.5:554/stream1"
assert am._no_login("rtsp://user:secret@10.0.0.5:554/stream1") == "rtsp://10.0.0.5:554/stream1"
assert am._no_login("rtsp://10.0.0.5:554/stream1") == "rtsp://10.0.0.5:554/stream1" and am._no_login(0) == "0"
src = open(os.path.join(HERE, "..", "jetson-backend", "activity_monitor.py")).read()
assert "source: {src}" not in src and "open: {src}" not in src

code = """
import sys, types, time, threading
sys.path.insert(0, %r)
sys.modules["ultralytics"] = types.SimpleNamespace(YOLO=object)
import activity_monitor as am
def stuck_here():
    time.sleep(3)
threading.Thread(target=stuck_here, daemon=True).start()
time.sleep(0.2)
t = am._trace_if_stuck(1000.0, 995.0, 0.0); assert t == 0.0
t = am._trace_if_stuck(1020.0, 1000.0, t); assert t == 1000.0
t = am._trace_if_stuck(1060.0, 1000.0, t); assert t == 1000.0
""" % os.path.join(HERE, "..", "jetson-backend")
out = os.path.join("/tmp", "vigil_stuck_%d.log" % os.getpid())
with open(out, "w") as f:                          # a file, as on the Jetson
    r = subprocess.run([sys.executable, "-c", code], stdout=f, stderr=subprocess.PIPE, text=True)
log = open(out).read()
os.remove(out)
assert r.returncode == 0, r.stderr[-600:]
assert log.count("[STUCK]") == 1 and "stuck_here" in log, log[-600:]
print("ALL PASS")
