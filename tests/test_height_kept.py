"""HEIGHT_KEPT_V1: the person's standing height is not forgotten after 8 seconds (90 pictures at the live 11 a second).
The model comparison of 2026-12-24 (43 lab clips, 5 models) showed three results of forgetting it:
kneeling on purpose alerted early, a crouch counted as sitting on the floor, and someone already in a chair when
VIGIL started had no height at all, so sliding off it was missed. Later alerts for postures people hold on purpose,
never silent ones."""
import test_seat_slide as S

T, am = S.T, S.am
FPS = S.FPS


def hands_and_knees(seconds, x=900.0):
    """Down to hands and knees to look under something: body level, hips well above the knees."""
    fr = T.fall_sim.sequence([("stand", 4)], fps=FPS, x0=x)
    for _t, k in fr:
        k[:, 1] -= 120                                   # the whole body well inside the picture
    t0, k0 = fr[-1]
    foot = float(max(k0[15][1], k0[16][1])); H = foot - float(k0[:, 1].min())
    k = k0.copy()
    for i in range(17):
        k[i][0] = x + (0.30 * H if i <= 4 else 0.24 * H if i <= 10 else 0.0 if i <= 14 else -0.24 * H) + (6 if i % 2 else -6)
        k[i][1] = foot - (0.36 * H if i <= 4 else 0.32 * H if i <= 6 else 0.02 * H if i <= 10 else 0.27 * H if i <= 12 else 0.02 * H)
    return fr + [(t0 + (n + 1) / FPS, k + 0) for n in range(int(seconds * FPS))]


def play(frames):
    T.reset(); c, t0 = T.Client(), T.CLOCK[0]
    for t, k in frames:
        T.CLOCK[0] = t0 + t
        am._fall_per_person([k], [1], T.SHAPE, c)
    return [round(t - t0, 1) for t, _m in c.alerts]


def test_kneeling_to_look_under_something_gets_its_full_20_seconds():
    a = play(hands_and_knees(17))
    assert a == [], a
    a = play(hands_and_knees(30))                       # later, never silent
    assert len(a) == 1 and 23 <= a[0] <= 26, a


def test_a_crouch_gets_20_seconds_and_sitting_on_the_floor_15():
    def at(rise, seconds=30):
        fr = T.fall_sim.sequence([("stand", 4), ("sit_floor", 0.8), ("sit_floor", seconds)], fps=FPS, x0=900.0, noise=0.0)
        H = float(max(fr[0][1][15][1], fr[0][1][16][1]) - fr[0][1][:, 1].min())
        for t, k in fr:
            if t > 4.8:
                k[15:17, 1] = (k[11][1] + k[12][1]) / 2 + rise * H   # hips this far above the ankles
        return play(fr)
    sat, crouched = at(0.0), at(0.14)
    assert len(sat) == 1 and 18.5 <= sat[0] <= 21, sat
    assert len(crouched) == 1 and 23.5 <= crouched[0] <= 26, crouched


def test_someone_already_in_a_chair_when_vigil_starts_is_still_covered():
    for seed in range(6):
        fr = T.fall_sim.sequence([("sit_chair", 1), ("sit_chair", 20), ("sit_floor", 0.8), ("sit_floor", 25)], fps=FPS, seed=seed, x0=900.0)
        fr = [f for f in fr if f[0] >= 1.5]             # the first picture already shows them sitting
        a = play(fr)
        assert len(a) == 1, (seed, a)
        a = play([f for f in fr if f[0] < 21])
        assert a == [], (seed, a)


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
