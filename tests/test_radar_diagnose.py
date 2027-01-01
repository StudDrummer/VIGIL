"""RADAR_DIAGNOSE_V1: the diagnosis must tell apart a radar that keeps, forgets or refuses its settings."""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "relay", "radar"))
os.environ["VIGIL_RADAR_START_S"] = "0.5"
import radar_diagnose as rd  # noqa: E402
import radar_sim  # noqa: E402
import vigil_radar as vr  # noqa: E402


def run(change=None):
    s = radar_sim.Sim(mode=1)
    if change:
        change(s)
    r = vr.Radar(vr.Port(s.path))
    assert r.alive(3)
    lines = []
    v = rd.diagnose(r.port, 244, lines.append, pause=0.1)
    r.port.close()
    s.stop()
    return v, "\n".join(lines), s


v, text, s = run()
assert v.startswith("KEPT"), text
assert s.saved["height_cm"] == 244 and s.saved["still_s"] == 200 and s.restarts == 1
assert "270 (raw 01 0e)" in text, "the value before must be shown with its raw bytes: " + text


def refuse(s):
    s.refuse_settings = True


v, text, _ = run(refuse)
assert v.startswith("REFUSED") and "height_cm" in v, text


def forget(s):
    old = dict(s.saved)
    real = s._send

    def send(data):
        real(data)
        if data[2:4] == b"\x01\x02":
            s.saved.update(old)
    s._send = send


v, text, _ = run(forget)
assert v.startswith("LOST AT RESTART"), text
print("radar diagnosis: kept, refused and forgotten are told apart")
