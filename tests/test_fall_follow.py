"""FALL_FOLLOW_V1: a fall is reported although the tracker gives the person a new number halfway down, with someone
else in the picture, with clothes on a hook that look like a person, or when the camera is unsure about the shape
on the floor. Found by replaying 160 public clips of four people (68 falls) with a second person beside them."""
import types
import numpy as np
import test_fall_episode as T

am = T.am
am.FallDetector._load_zones = staticmethod(lambda: [])
FALL = [("stand", 4), ("lie", 0.7), ("lie", 12)]
QUIET = [("stand", 4), ("sit_chair", 1.5), ("sit_chair", 12)]


class Tensor(np.ndarray):
    """What the camera code uses of a torch tensor (the test machine has no torch)."""
    def cpu(self):
        return self

    def numpy(self):
        return np.asarray(self)


def tensor(x):
    return np.asarray(x).view(Tensor)


def seq(steps, seed, x0, fps=8.0):
    return list(T.fall_sim.sequence(steps, fps=fps, seed=seed, x0=x0))


def play(tracks, n_real=None):
    """tracks: list of (frames, number(t)); a number of None hides that person in that frame."""
    T.reset(); c = T.Client(); t0 = T.CLOCK[0]
    for rows in zip(*[f for f, _n in tracks]):
        t = rows[0][0]; T.CLOCK[0] = t0 + t
        seen = [(k, num(t)) for (tt, k), (_f, num) in zip(rows, tracks) if num(t) is not None]
        am.select_all_persons_tracked._n_real = len(seen) if n_real is None else n_real(t)
        am._fall_lost_tick(T.CLOCK[0], T.SHAPE, c)
        if seen:
            am._fall_per_person([k for k, _ in seen], [i for _, i in seen], T.SHAPE, c)
    return [round(t - t0, 1) for t, _m in c.alerts]


def test_new_number_halfway_down_with_someone_else_there():
    for seed in range(8):
        for other in (seq([("stand", 17)], seed + 50, 1500.0), seq(QUIET, seed + 50, 1500.0)):
            for when in (4.2, 4.5, 4.9):
                got = play([(seq(FALL, seed, 500.0), lambda t: 1 if t < when else 7), (other, lambda t: 2)])
                assert len(got) == 1, ("new number at %.1f s" % when, seed, got)


def test_two_numbers_for_a_moment():
    """The old box and the new one are both there for a few pictures."""
    for seed in range(6):
        f = seq(FALL, seed, 500.0)
        got = play([(f, lambda t: 1 if t < 5.0 else None), (f, lambda t: 7 if t > 4.4 else None)])
        assert len(got) == 1, (seed, got)


def test_nobody_falls():
    for seed in range(8):
        a, b = seq(QUIET, seed, 500.0), seq([("stand", 17.5)], seed + 9, 1400.0)
        assert play([(a, lambda t: 1 if t < 4.6 else 7), (b, lambda t: 2)]) == []
        assert play([(a, lambda t: 1), (b, lambda t: 2 if t < 6 else None)]) == []       # the other one leaves


def test_someone_resting_does_not_inherit_a_walker():
    """A walker goes past someone lying on the floor for a long time already: that is not a new fall."""
    for seed in range(6):
        lying = seq([("lie", 17)], seed, 900.0)
        walker = seq([("stand", 17)], seed + 5, 1000.0)
        assert play([(walker, lambda t: 2 if t < 8 else None), (lying, lambda t: 1)]) == [], seed


def test_out_of_sight_while_someone_else_is_in_view():
    for seed in range(6):
        got = play([(seq(FALL, seed, 500.0), lambda t: 1 if t < 5.2 else None), (seq([("stand", 16.7)], seed + 3, 1500.0), lambda t: 2)])
        assert len(got) == 1, (seed, got)


def test_clothes_on_a_hook_do_not_reset_the_fall():
    for seed in range(6):
        f, hook = seq(FALL, seed, 700.0), seq([("stand", 16.7)], 77, 1700.0)
        gap = lambda t: 4.4 < t < 4.9                         # only the clothes are seen for half a second
        got = play([(f, lambda t: None if gap(t) else 1 if t < 4.6 else 7), (hook, lambda t: 3 if gap(t) else None)],
                   n_real=lambda t: 0 if gap(t) else 1)
        assert len(got) == 1, (seed, got)


def test_unsure_about_the_shape_on_the_floor():
    """Below the usual certainty a shape counts only where someone was just seen going down."""
    def result(k, conf, num):
        p = k[k[:, 2] > .2]
        b = [p[:, 0].min(), p[:, 1].min(), p[:, 0].max(), p[:, 1].max()]
        return types.SimpleNamespace(orig_shape=T.SHAPE, keypoints=types.SimpleNamespace(data=tensor(np.array([k], np.float32))),
                                     boxes=types.SimpleNamespace(id=None if num is None else tensor([num]), conf=tensor([conf]), xyxy=tensor(np.array([b], np.float32))))

    def go(steps, sure_until, seed):
        T.reset(); am._GHOST_SEEN.clear(); c = T.Client(); t0 = T.CLOCK[0]; n = 0
        for t, k in seq(steps, seed, 700.0):
            T.CLOCK[0] = t0 + t
            am._fall_lost_tick(T.CLOCK[0], T.SHAPE, c)
            sure = t < sure_until
            got = am.select_all_persons_tracked(result(np.asarray(k, np.float32), .9 if sure else .3, 1 if sure else None), .25)
            n += bool(got) and not sure
            assert sure or am.select_all_persons_tracked._n_real == 0, "an unsure shape must never be given a name"
            if got:
                am._fall_per_person([p for p, _ in got], [i for _, i in got], T.SHAPE, c)
        return len(c.alerts), n
    for seed in range(6):
        assert go(FALL, 5.0, seed)[0] == 1, seed
        assert go(QUIET, 4.0, seed) == (0, 0), "an unsure shape was accepted although nobody had gone down"


def in_bed(steps_floor, seed, fps=8.0):
    """Lying on the bed for 12 s, then (steps_floor) on the floor beside it. The bed is marked in the app."""
    bed = seq([("lie_bed", 12)], seed, 900.0, fps)
    out = [(t, k) for t, k in bed]
    return out + [(12.0 + t, k) for t, k in seq(steps_floor, seed + 1, 960.0, fps)]


def with_bed(frames, zone):
    keep = am.FallDetector._in_zone
    am.FallDetector._in_zone = lambda self, pts, sh: zone(float(pts[:, 1].mean()) / T.SHAPE[0])
    try:
        return play([(frames, lambda t: 1)])
    finally:
        am.FallDetector._in_zone = keep


def bed_edge():
    b = np.mean([k[k[:, 2] >= .25][:, 1].mean() for _t, k in seq([("lie_bed", 5)], 1, 900.0)]) / T.SHAPE[0]
    f = np.mean([k[k[:, 2] >= .25][:, 1].mean() for _t, k in seq([("lie", 5)], 1, 900.0)]) / T.SHAPE[0]
    return (b + f) / 2


def test_falling_out_of_bed():
    """BED_FALL_V1: resting on the bed, then lying on the floor beside it: reported within seconds, not after a minute."""
    edge = bed_edge()
    for seed in range(8):
        got = with_bed(in_bed([("lie", 14)], seed), lambda y: y < edge)
        assert len(got) == 1 and 12 < got[0] < 20, (seed, got)


def test_lying_in_bed_near_its_edge_stays_quiet():
    """The middle of the body wanders over the drawn edge while turning over."""
    edge = np.mean([k[k[:, 2] >= .25][:, 1].mean() for _t, k in seq([("lie_bed", 5)], 1, 900.0)]) / T.SHAPE[0]
    for seed in range(8):
        assert with_bed(seq([("lie_bed", 30)], seed, 900.0), lambda y: y < edge) == [], seed


def test_out_of_sight_beside_clothes_on_a_hook():
    for seed in range(6):
        f, hook = seq(FALL, seed, 500.0), seq([("stand", 16.7)], 77, 1700.0)
        got = play([(f, lambda t: 1 if t < 5.2 else None), (hook, lambda t: 3 if t >= 5.2 else None)], n_real=lambda t: 1 if t < 5.2 else 0)
        assert len(got) == 1, (seed, got)


if __name__ == "__main__":
    import sys
    bad = 0
    for n, f in list(globals().items()):
        if n.startswith("test_") and callable(f):
            try:
                f(); print("ok  ", n)
            except AssertionError as e:
                bad += 1; print("FAIL", n, str(e)[:300])
    print("ALL PASS" if not bad else "%d FAILED" % bad); sys.exit(bad)
