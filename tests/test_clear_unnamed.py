"""CLEAR_UNNAMED_V1: one tap forgets everyone without a name, in the database and in the camera's memory.
Named people, people marked away and the resident keep everything."""
import os
import re
import sqlite3
import sys
import tempfile

import numpy as np

os.environ["VIGIL_REID_NOLOAD"] = "1"
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "jetson-backend"))
SRC = open(os.path.join(HERE, "..", "jetson-backend", "Server.py"), encoding="utf-8").read()

DB = os.path.join(tempfile.mkdtemp(), "vigil.db")
c = sqlite3.connect(DB)
c.execute("CREATE TABLE config (id INTEGER, resident_person_id TEXT)")
c.execute("INSERT INTO config VALUES (1, 'res')")
c.execute("CREATE TABLE persons (id TEXT, name TEXT, is_resident INTEGER, away INTEGER)")
c.executemany("INSERT INTO persons VALUES (?,?,?,?)", [("mom", "Mom", 0, 0), ("sis", "Sister", 0, 1), ("res", None, 0, 0),
                                                       ("res2", "", 1, 0), ("u1", None, 0, 0), ("u2", " ", 0, 0)])
for t in ("person_detections", "person_baselines", "person_activity", "face_events"):      # person_faces_in is made on first use
    c.execute("CREATE TABLE %s (person_id TEXT)" % t)
    c.executemany("INSERT INTO %s VALUES (?)" % t, [("mom",), ("u1",)])
c.execute("CREATE TABLE person_alerts (id INTEGER, resolved INTEGER, person_ids TEXT)")
c.executemany("INSERT INTO person_alerts VALUES (?,0,?)", [(1, '["u1"]'), (2, '["mom"]')])
c.commit()


def test_server():
    body = re.search(r"(def clear_unnamed\(\):.*?)\n\n\n", SRC, re.S).group(1)
    ns = {"jsonify": lambda d: d, "get_db": lambda: sqlite3.connect(DB), "sqlite3": sqlite3}
    exec(body, ns)
    assert ns["clear_unnamed"]() == {"status": "ok", "cleared": 2}
    left = {r[0] for r in c.execute("SELECT id FROM persons")}
    assert left == {"mom", "sis", "res", "res2"}, left
    assert [r[0] for r in c.execute("SELECT person_id FROM person_activity")] == ["mom"]
    assert c.execute("SELECT id, resolved FROM person_alerts ORDER BY id").fetchall() == [(1, 1), (2, 0)]
    assert c.execute("SELECT src, dst, applied FROM person_corrections").fetchall() == [("*unnamed*", "__deleted__", 0)]
    assert ns["clear_unnamed"]()["cleared"] == 0                      # nobody left without a name: no error
    assert '@app.route("/persons/unnamed/clear", methods=["POST"])\n@require_api_key' in SRC


def test_camera_memory():
    import person_hook as ph
    import vigil_reid as vr
    ph.__file__ = os.path.join(os.path.dirname(DB), "person_hook.py")      # the camera reads vigil.db beside itself
    g = vr.Gallery()
    g.save = lambda force=False: None
    g.vecs = {p: np.ones((3, 4), np.float32) for p in ("mom", "sis", "u1", "long_gone")}
    ph._VR = type("V", (), {"GALLERY": g})
    for p in ("mom", "u1"):
        ph._signatures[p] = ph._PersonSignature(p)
        ph._track_to_pid[{"mom": 1, "u1": 2}[p]] = p
    if ph._V8 is not None:
        ph._V8.save = lambda force=False: None
        ph._V8.face_gal.update({"sis": [np.ones(4)], "long_gone": [np.ones(4)]})
    ph._corr_check[0] = 0
    ph._apply_corrections()
    assert set(g.vecs) == {"mom", "sis"}, set(g.vecs)                  # away people keep their looks
    assert set(ph._signatures) & {"mom", "u1"} == {"mom"} and ph._track_to_pid == {1: "mom"}
    if ph._V8 is not None:
        assert "sis" in ph._V8.face_gal and "long_gone" not in ph._V8.face_gal
    assert c.execute("SELECT COUNT(*) FROM person_corrections WHERE applied=0").fetchone()[0] == 0


test_server()
test_camera_memory()
print("ALL PASS")
