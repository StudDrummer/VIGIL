"""THRESHOLDS_FAST_V1: learning how alike people look must never hold up fall detection. On 2026-12-24 it froze the
camera program for 133 s when the first person came into view after a restart (130 saved looks, names not loaded)."""
import os
import sys
import time
import types

import numpy as np

os.environ["VIGIL_REID_NOLOAD"] = "1"
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "jetson-backend"))
import vigil_reid as vr  # noqa: E402

rng = np.random.default_rng(1)


def gallery(sizes, dim=384):
    g = vr.Gallery()
    g.vecs, g.named, g.proj, g.th = {}, set(), None, None
    for i, n in enumerate(sizes):
        c = rng.normal(0, 1, dim)
        v = (0.6 * rng.normal(0, 1, dim)[None] + c[None] + 0.8 * rng.normal(0, 1, (n, dim))).astype(np.float32)
        g.vecs["p%d" % i] = v / np.linalg.norm(v, axis=1, keepdims=True)
    return g


def one_at_a_time(g, people):
    """The old way, word for word: the numbers must not change."""
    gen, imp = [], []
    for p in people:
        v = g.vecs[p]
        for i in range(len(v)):
            s = g._sim(np.delete(v, i, axis=0), v[i][None])[:, 0]
            gen.append(float(np.sort(s)[-3:].mean()))
            for q in people:
                if q != p:
                    imp.append(float(np.sort(g._sim(g.vecs[q], v[i][None])[:, 0])[-3:].mean()))
    hi, lo = float(np.percentile(imp, 99)), float(np.percentile(gen, 10))
    acc = min(max(hi + 0.02, 0.72 - 0.06), 0.72 + 0.04)
    return acc, 0.05 + (0.03 if lo < acc else 0.0)


for proj in (False, True):
    small = gallery([8, 20, 35, 9])
    if proj:
        small.proj, small.cal = rng.normal(0, 0.1, (384, 64)).astype(np.float32), (0.9, 0.05)
    new, old = small.thresholds("dinov2"), one_at_a_time(small, list(small.vecs))
    assert abs(new[0] - old[0]) < 1e-5 and new[1] == old[1], (proj, new, old)

big = gallery([120] * 50 + [60] * 40 + [12] * 40)      # the size found on the Jetson
t = time.time()
big.thresholds("dinov2")
took = time.time() - t
print("130 saved looks: %.1f s" % took)
assert took < 3, took          # the old way takes 15 s on this machine, 133 s on the Jetson

# right after a start the family is loaded before anything is learned
import person_hook as ph  # noqa: E402

ph._named_cache[0], ph._named_cache[1] = 1e18, {"p1", "p2"}
seen = []
ph._VR = types.SimpleNamespace(EMBEDDER=types.SimpleNamespace(kind="dinov2"), GALLERY=types.SimpleNamespace(
    named=set(), thresholds=lambda k: seen.append(set(ph._VR.GALLERY.named)) or (0.72, 0.05)))
ph._v8_observe([], [1], [], None)
assert seen == [{"p1", "p2"}], seen
print("ALL PASS")
