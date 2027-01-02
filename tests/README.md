# Tests

| Kind | Files | Needs |
|---|---|---|
| Unit and logic tests | every `test_*.py` and `test_*.sh` except the four below | nothing: `bash tests/run_all.sh` |
| Live validation | `test_end_to_end.py`, `test_falls.py`, `test_multiperson.py`, `test_reid_safe.py` | the camera service running on the Jetson |
| Labs | `fall_lab.py`, `identity_lab.py` | the Jetson, the camera and people; run with `--check` first |
| Calibration | `calibrate_gait.py`, `calibrate_face.py`, `face_calibrate_v2.py` | the Jetson and the camera |

The labs save their results after every trial and resume if the connection
drops. Each packs a results file in the home folder
(`vigil_fall_lab.tar.gz`, `vigil_identity_lab.tar.gz`, and `vigil_door_walks.tar.gz` from `identity_lab.py --doors`). The fall lab's
recordings can be replayed against the current code with `tools/fall_eval.py`.
With `--video`, the fall lab also keeps a clip of each trial on the Jetson (never
packed), so `tools/pose_compare.py` can test other pose models (TensorRT engines from
`tools/export_engines.sh`, YOLO26 n and s) and trackers on exactly those trials before VIGIL switches
(`VIGIL_POSE_MODEL`). `--night` repeats the trials with the lights off, `--two-people` adds a two-person
fall, and `--soak 120` measures false alerts per hour over two hours of ordinary life. The full order
of the weekend labs is in docs/LABS.md; why each change is being measured is in docs/MODEL_RESEARCH.md.
