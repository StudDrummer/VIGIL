"""FALL_EPISODE_V1: one fall, one alert. Replays the Nov 16 storm (someone on the floor
who keeps shifting, with the tracker handing out new IDs) through the real alert path,
and checks that getting up, or a fall somewhere else, still alerts."""
import os
import sys
import types

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "tools"))
sys.path.insert(0, os.path.join(HERE, "..", "jetson-backend"))
sys.modules.setdefault("ultralytics", types.SimpleNamespace(YOLO=object))
import activity_monitor as am  # noqa: E402
import fall_sim  # noqa: E402

SHAPE = (1080, 1920)
CLOCK = [1e6]
am.time = types.SimpleNamespace(time=lambda: CLOCK[0], sleep=lambda s: None, monotonic=lambda: CLOCK[0])


class Client:
    def __init__(self): self.alerts = []
    def alert_fall(self, hip, torso, message="Fall detected by camera"): self.alerts.append((CLOCK[0], message))
    def _post(self, *a, **k): pass


def reset():
    am._FALL_BY_TID.clear(); am._TID_SEEN.clear(); am._FALL_EPISODES[:] = []
    am._FALL_SOLO[0] = None; am._FALL_SOLO[1] = 0.0; am._FALL_LAST_ALERT[0] = 0.0
    CLOCK[0] += 10000


def play(client, steps, tid=1, x0=900.0, fps=5.0, seed=0, new_id_every=None, extra=None):
    """Feed one person's movement through the camera loop's fall path. extra: another
    person's (kp) standing still elsewhere, to make it a two-person room."""
    t0 = CLOCK[0]
    for t, kp in fall_sim.sequence(steps, fps=fps, seed=seed, x0=x0):
        CLOCK[0] = t0 + t
        this = tid + (int(t // new_id_every) if new_id_every else 0)
        persons, tids = [kp], [this]
        if extra is not None:
            persons.append(extra); tids.append(999)
        am._fall_per_person(persons, tids, SHAPE, client)
    CLOCK[0] = t0 + t + 1.0 / fps


# an hour of someone sitting (no bed or couch area drawn there) who keeps slumping
# sideways and sitting back up: what set off an alert a minute on Nov 16
RESTLESS = [("stand", 2), ("sit_chair", 2), ("sit_chair", 5)] + [("lie", 0.8), ("lie", 45), ("sit_chair", 1.5), ("sit_chair", 12)] * 60


def test_storm_is_one_alert():
    am.FALL_EPISODE = False; reset(); old = Client()
    play(old, RESTLESS, new_id_every=30.0)
    am.FALL_EPISODE = True; reset(); new = Client()
    play(new, RESTLESS, new_id_every=30.0)
    hours = (new.alerts[-1][0] - new.alerts[0][0]) / 3600.0 if len(new.alerts) > 1 else 0
    print("restless hour on the floor: %d alerts before, %d now" % (len(old.alerts), len(new.alerts)))
    assert len(old.alerts) >= 10, "the test no longer reproduces the storm (%d)" % len(old.alerts)
    assert 1 <= len(new.alerts) <= 3, new.alerts            # the fall, then at most one every 30 minutes
    assert all(b[0] - a[0] >= am.FALL_REARM_MAX_S - 1 for a, b in zip(new.alerts, new.alerts[1:])), hours


def test_getting_up_and_falling_again_alerts_again():
    reset(); c = Client()
    play(c, [("stand", 2), ("lie", 0.8), ("lie", 15)])
    assert len(c.alerts) == 1, c.alerts
    play(c, [("lie", 1), ("kneel", 2), ("stand", 2), ("stand", 8)])          # helped up, on their feet
    play(c, [("stand", 2), ("lie", 0.8), ("lie", 15)])                        # and goes down again
    assert len(c.alerts) == 2, c.alerts


def test_sitting_up_is_not_getting_up():
    reset(); c = Client()
    play(c, [("stand", 2), ("lie", 0.8), ("lie", 15), ("sit_floor", 2), ("sit_floor", 30), ("lie", 1.5), ("lie", 90)])
    assert len(c.alerts) == 1, c.alerts


def test_second_person_elsewhere_still_alerts():
    reset(); c = Client()
    play(c, [("stand", 2), ("lie", 0.8), ("lie", 15)], tid=1, x0=500.0)
    assert len(c.alerts) == 1
    down = fall_sim.sequence([("lie", 1)], x0=500.0)[-1][1]                  # the first person stays where they fell
    CLOCK[0] += 40
    t0 = CLOCK[0]
    for t, kp in fall_sim.sequence([("stand", 2), ("lie", 0.8), ("lie", 15)], x0=1500.0, seed=3):
        CLOCK[0] = t0 + t
        am._fall_per_person([down + np.random.default_rng(int(t * 10)).normal(0, 2, down.shape) * [1, 1, 0], kp], [1, 2], SHAPE, c)
    assert len(c.alerts) == 2, c.alerts


def test_someone_walking_past_does_not_reopen_it():
    reset(); c = Client()
    play(c, [("stand", 2), ("lie", 0.8), ("lie", 15)], tid=1, x0=500.0)
    walker = fall_sim.sequence([("stand", 1)], x0=1500.0)[-1][1]             # another person on their feet across the room
    play(c, [("sit_floor", 2), ("sit_floor", 6), ("lie", 2), ("lie", 70)] * 6, tid=1, x0=500.0, new_id_every=30.0, extra=walker)
    assert len(c.alerts) == 1, c.alerts


# LAB_1224_V1: what the lab of 2026-12-24 found, in made-up movement (the recordings stay private) ----------
def frames(c, steps, tid=1, x0=900.0, fps=5.0, unseen=0.0):
    """Movement, then `unseen` seconds with nobody in view, the way the camera loop calls it."""
    t0 = CLOCK[0]
    for t, kp in (fall_sim.sequence(steps, fps=fps, x0=x0) if steps else []):
        CLOCK[0] = t0 + t
        if hasattr(am, "_fall_lost_tick"):
            am._fall_lost_tick(CLOCK[0], SHAPE, c)
        am._fall_per_person([kp], [tid], SHAPE, c)
    for _ in range(int(unseen * fps)):
        CLOCK[0] += 1.0 / fps
        if hasattr(am, "_fall_lost_tick"):
            am._fall_lost_tick(CLOCK[0], SHAPE, c)
    CLOCK[0] += 1.0 / fps


def test_an_old_alert_never_hides_a_fall_after_walking_elsewhere():
    reset(); c = Client()
    frames(c, [("stand", 2), ("lie", 0.8), ("lie", 10), ("kneel", 2)], x0=500.0)
    frames(c, [("stand", 1), ("stand", 6), ("sit_chair", 1.5), ("sit_chair", 2)], x0=1600.0)   # on their feet, but across the room
    frames(c, [("sit_chair", 3), ("lie", 0.8), ("lie", 40)], x0=500.0)          # sat down, then fell where the old alert was
    assert len(c.alerts) == 2, c.alerts


def test_a_fall_that_ends_out_of_view_alerts_once():
    reset(); c = Client()
    frames(c, [("stand", 3), ("lie", 0.8), ("lie", 1)], unseen=40)
    assert len(c.alerts) == 1 and "out of the camera" in c.alerts[0][1], c.alerts
    for steps in ([("stand", 5)], [("stand", 2), ("sit_chair", 2), ("sit_chair", 3)], [("stand", 2), ("bend", 1), ("bend", 2), ("stand", 1)]):
        reset(); c = Client()
        frames(c, steps, unseen=60)                              # walked out, or a chair hides them: nothing
        assert not c.alerts, (steps, c.alerts)


def test_lost_on_the_way_down_is_still_a_fall():
    reset(); c = Client()
    frames(c, [("stand", 3)], unseen=3.4)                        # the camera loses them while they fall
    frames(c, [("lie", 0.2), ("lie", 8)])
    assert len(c.alerts) == 1, c.alerts


def test_sitting_up_after_going_down_gets_longer_but_still_alerts():
    fd = am.FallDetector()
    kp = fall_sim.sequence([("sit_floor", 1)])[-1][1]
    assert fd._held_posture(kp, fd._torso_deg(kp), 1.2, 500.0)
    for flat in ("lie", "lie_toward"):
        k = fall_sim.sequence([(flat, 1)])[-1][1]
        assert not fd._held_posture(k, fd._torso_deg(k), 2.5, 560.0), flat
    fd.soft = [6, 10]
    assert fd.hold_needed() == fd.SOFT_HOLD_S <= 20
    fd.soft = [4, 10]
    assert fd.hold_needed() == fd.HOLD_S


# NIGHT_LAB_V1: the four falls missed in the dark on 2026-12-24 --------------------------------------------
def test_moving_to_a_chair_across_the_room_ends_the_old_alert():
    reset(); c = Client()
    frames(c, [("stand", 2), ("lie", 0.8), ("lie", 10), ("kneel", 2)], x0=500.0)
    frames(c, [("sit_chair", 2), ("sit_chair", 8), ("lie", 0.8), ("lie", 40)], x0=1500.0)      # never seen standing
    frames(c, [("sit_chair", 2), ("sit_chair", 1), ("lie", 0.8), ("lie", 12)], x0=500.0)       # and slides off at the old spot
    assert len(c.alerts) == 3, c.alerts


def test_found_lying_after_the_camera_lost_them_mid_room():
    reset(); c = Client()
    frames(c, [("stand", 4)], x0=1100.0, unseen=20)             # standing in the middle, then invisible
    frames(c, [("lie", 0.2), ("lie", 8)], x0=1100.0)
    assert len(c.alerts) == 1, c.alerts
    reset(); c = Client()
    frames(c, [("stand", 4)], x0=60.0, unseen=20)               # lost at the edge: walked out
    frames(c, [("sit_chair", 1), ("sit_chair", 8)], x0=1100.0)
    assert not c.alerts, c.alerts


def test_lost_half_way_down():
    reset(); c = Client()
    t0 = CLOCK[0]
    for t, kp in fall_sim.sequence([("stand", 3), ("lie_toward", 1.0)], fps=10.0):
        if t <= 3.65:                                            # the last picture is from the middle of the drop
            CLOCK[0] = t0 + t
            am._fall_per_person([kp], [1], SHAPE, c)
    for _ in range(100):
        CLOCK[0] += 0.2
        am._fall_lost_tick(CLOCK[0], SHAPE, c)
    assert len(c.alerts) == 1, c.alerts


if __name__ == "__main__":
    test_storm_is_one_alert(); test_getting_up_and_falling_again_alerts_again(); test_sitting_up_is_not_getting_up()
    test_second_person_elsewhere_still_alerts(); test_someone_walking_past_does_not_reopen_it()
    test_an_old_alert_never_hides_a_fall_after_walking_elsewhere(); test_a_fall_that_ends_out_of_view_alerts_once()
    test_lost_on_the_way_down_is_still_a_fall(); test_sitting_up_after_going_down_gets_longer_but_still_alerts()
    test_moving_to_a_chair_across_the_room_ends_the_old_alert(); test_found_lying_after_the_camera_lost_them_mid_room()
    test_lost_half_way_down()
    print("ALL PASS")
