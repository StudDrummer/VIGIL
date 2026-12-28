"""RELABEL_V1: falls a person did must never be reported as dummy drops, and correcting that must not touch the recordings."""
import io
import json
import os
import sys
import tempfile
from contextlib import redirect_stdout

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "relay", "radar"))
TMP = os.environ["VIGIL_RADAR_DIR"] = tempfile.mkdtemp()
import vigil_radar as vr  # noqa: E402

D = os.path.join(TMP, "2026-12-29_0101_living-room-pilot_water-off")
os.makedirs(D)
wanted = {"height_cm": 225, "fall_s": 5, "sensitivity": 3}
json.dump({"place": "living-room (pilot)", "water": "off", "simulated": False, "done": True, "settings_wanted": wanted}, open(D + "/session.json", "w"))
with open(D + "/trials.jsonl", "w") as f:
    for n, (kind, hit) in enumerate([("drop", 0), ("drop", 1), ("drop", 1), ("drop", 1), ("mat", 1), ("mat", 0), ("mat", 1), ("mat", 1), ("move", 0)]):
        f.write(json.dumps({"n": n + 1, "kind": kind, "what": "dummy dropped on the mat" if kind == "drop" else kind, "at": "x", "seconds": 40,
                            "alarms": hit, "first_alarm_s": 8.0 if hit else None, "person_seen": 1.0, "ok": True, "note": ""}) + "\n")
raw = open(D + "/trials.jsonl", "rb").read()


def run(*argv):
    out = io.StringIO()
    with redirect_stdout(out):
        code = vr.main(list(argv))
    return code, out.getvalue()


code, text = run("report")
assert code == 0 and "Dummy drops detected     3 of 4" in text, text
code, text = run("relabel", "--folder", os.path.basename(D), "--why", "There was no dummy.")
assert code == 0 and "6 of 8 (75%, range 41-93%)" in text and "Corrected: " in text and "There was no dummy." in text, text
assert "ummy drops detected" not in text and "does not breathe" not in text, text
assert open(D + "/trials.jsonl", "rb").read() == raw, "the recordings must stay as they were"
csv = open(TMP + "/all_trials.csv").read()
assert csv.count("a person, controlled fall on the mat") == 4 and csv.count(",dummy drop") == 4, csv
assert "falls by a person, found" in open(TMP + "/charts.html").read() and "dummy drops found" not in open(TMP + "/charts.html").read()
code, text = run("relabel", "--folder", "no-such-test", "--why", "x")
assert code == 1 and "no test called" in text, text
print("relabel: 6 of 8 by a person, recordings untouched")
