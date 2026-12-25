"""SEAT_SLIDE_V1: someone who drops quickly to the floor and stays SITTING there is still reported.
The rule compares the body with the person's standing height. The live camera (about 11 pictures a second)
kept only 8 seconds of it, so the 15 seconds never finished; and someone who had been in a chair for a while
had no standing height left at all. Sitting down on the floor slowly must stay quiet."""
import test_fall_episode as T

am = T.am
am.FallDetector._load_zones = staticmethod(lambda: [])      # no bed or couch near the fall
FPS = 11.0                       # the live camera's speed (camera.log, Dec 24)
SITS = "Someone went down quickly and is still sitting there"


def run(steps, seeds=range(12), fps=FPS):
    out = []
    for s in seeds:
        T.reset(); c = T.Client(); t0 = T.CLOCK[0]
        T.play(c, steps, fps=fps, seed=s, x0=600.0 + 60 * s)
        out.append([(round(t - t0, 1), m) for t, m in c.alerts])
    return out


def test_a_slide_that_ends_sitting_is_reported_at_the_live_speed():
    for name, before in (("off a chair", [("stand", 2), ("sit_chair", 2), ("sit_chair", 3)]),
                         ("legs give way", [("stand", 4)])):
        r = run(before + [("sit_floor", 0.8), ("sit_floor", 25)])
        got = sum(1 for a in r if len(a) == 1)
        print("%s: %d of %d reported" % (name, got, len(r)))
        assert got == len(r), (name, r)


def test_a_slide_after_a_long_time_in_the_chair_is_reported():
    r = run([("stand", 3), ("sit_chair", 2), ("sit_chair", 120), ("sit_floor", 0.8), ("sit_floor", 25)], seeds=range(6))
    assert all(len(a) == 1 for a in r), r


def test_the_alert_says_what_was_seen():
    a = run([("stand", 4), ("sit_floor", 0.8), ("sit_floor", 25)], seeds=[0])[0]
    assert a and a[0][1] == SITS, a


def test_the_phone_says_the_same_and_never_a_minute_on_the_floor():
    import ast, json, os
    src = open(os.path.join(T.HERE, "..", "jetson-backend", "Server.py")).read()
    fn = [n for n in ast.parse(src).body if isinstance(n, ast.FunctionDef) and n.name == "_fall_push_text"]
    ns = {}; exec(compile(ast.Module(fn, []), "Server.py", "exec"), ns)
    say = lambda m: ns["_fall_push_text"](json.dumps({"message": m}), ("default",))
    t = say(am.SEAT_MESSAGE)
    assert "still sitting" in t[1] and "minute" not in t[1] and t[2] == "urgent", t
    assert "over a minute" in say("Person on the floor for over 60 seconds")[1]
    assert say("Fall detected by camera") == ("default",)
    assert "floor" not in am.SEAT_MESSAGE.lower()            # the cloud's e-mails look for that word too


def test_sitting_down_slowly_or_getting_up_again_stays_quiet():
    for steps in ([("stand", 2), ("kneel", 3), ("sit_floor", 3), ("sit_floor", 60)],
                  [("stand", 4), ("sit_floor", 1.3), ("sit_floor", 9), ("stand", 1.5), ("stand", 10)],
                  [("stand", 3), ("sit_chair", 0.9), ("sit_chair", 60)]):
        r = run(steps)
        assert not any(r), (steps, r)


if __name__ == "__main__":
    fails = 0
    for n, f in list(globals().items()):
        if n.startswith("test_"):
            try:
                f(); print("ok  ", n)
            except AssertionError as e:
                fails += 1; print("FAIL", n, str(e)[:260])
    print("ALL PASS" if not fails else "%d FAILED" % fails)
    raise SystemExit(1 if fails else 0)
