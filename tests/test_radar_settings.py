"""SLOW_SETTINGS_V1: the first real C1001 (2026-12-28) answered every setting and then lost those written just before its
restart, and it forgets two of them at every restart. Both must end in a radar that is set up right, or in an error."""
import os
import sys
from concurrent.futures import ThreadPoolExecutor

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "relay", "radar"))
os.environ["VIGIL_RADAR_START_S"] = "0.5"
import radar_sim  # noqa: E402
import vigil_radar as vr  # noqa: E402


def radar(**how):
    s = radar_sim.Sim(mode=1, boot_s=0.2)
    for k, v in how.items():
        setattr(s, k, v)
    r = vr.Radar(vr.Port(s.path))
    assert r.alive(3)
    return s, r


def test_needs_time_to_save():
    s, r = radar(save_s=0.35)
    got = r.configure({"height_cm": 244})
    assert (got["height_cm"], got["fall_s"], got["still_s"], got["empty_s"]) == (244, 5, 200, 1), got
    assert s.restarts == 1 and not r.held, "slow enough the first time: %s restarts" % s.restarts


def test_forgets_two_at_every_restart():
    s, r = radar(forgets=("still_s", "empty_s"), forgets_switches=True)
    r.configure({"height_cm": 244})
    extras = r.switch_extras()                         # this restarts the radar again
    got = r.settings()
    assert (got["height_cm"], got["fall_s"], got["still_s"], got["empty_s"]) == (244, 5, 200, 1), got
    assert sorted(r.held) == ["empty_s", "still_s"] and extras["heights"], (r.held, extras)


def test_forgetting_what_falls_depend_on_is_an_error():
    for name in ("height_cm", "fall_s", "sensitivity"):
        s, r = radar(forgets=(name,))
        try:
            r.configure({"height_cm": 244})
        except vr.RadarError as e:
            assert name in str(e), e
        else:
            assert False, name + " forgotten must be an error"


tests = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
with ThreadPoolExecutor(3) as pool:
    for t, f in [(t, pool.submit(t)) for t in tests]:
        f.result()
        print("ok ", t.__name__)
