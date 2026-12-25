# VIGIL models and pipeline research report (December 2026)

Scope: pose, fall detection, tracking, identity, gait, Jetson/cloud efficiency, low light and privacy.
Researched 2026-12-21. Every number has a source in section (e). Anything marked **[unverified]** could not be confirmed from a primary source, and anything marked **[estimate]** is my own arithmetic.

## Update 2026-12-24, after the day lab (LAB_1224_V1)

- **COCO accuracy does not predict seeing someone on the floor.** A small independent test (3 images, one lying person,
  indicative only) gave confidence 0.40 for yolo26n-pose, 0.61 for yolo26m, 0.89 for yolo11m. Another builder reports lying
  people found about 90% of the time with yolo11m-pose against about 47% with the nano. So the lab now also tries yolo11m-pose and yolo26m-pose, and
  prints "seen falling": how much of each fall clip the person was found in. No switch before that table.
- **RF-DETR Keypoint (preview)**: 71.8 keypoint AP, 9.7 ms on a T4, Apache-2.0 (solves the AGPL question). Not yet: 126 M
  parameters by one Roboflow page and 40.7 M by its repository, no Orin Nano figure published, and "preview" means its
  output may change. Look again when it leaves preview.
- **Lying or sitting down fast on purpose** is the known limit of any camera-only method: 2025-26 studies name it as the
  main source of their false alarms, and the ones that fix it add a floor pressure sensor. VIGIL keeps alerting.
- Real falls are harder than acted ones: 13 published detectors averaged 57% sensitivity on real falls of older adults.
  Lab scores are not real-world accuracy and must never be presented as such.
- Sources: dev.to/davidtimana (10 pose models); github.com/turko-dev/fall-detection; roboflow.com/blog/best-keypoint-detection-models;
  github.com/roboflow/rf-detr; preprints.org/manuscript/202609.0193; mdpi.com/1424-8220/26/21/6825;
  nature.com/articles/s41598-026-62060-x (Bagala et al.).

## What VIGIL runs today (confirmed by reading the code)

| Part | What the code actually does | File |
|---|---|---|
| Pose | `yolov8n-pose.pt` loaded as **PyTorch (.pt), not TensorRT**. Default imgsz 640, `CONF_THRESHOLD=0.25`, `TARGET_FPS=12`. `VIGIL_POSE_MODEL` env var switches the model | activity_monitor.py:81-84, 1986 |
| Tracker | `model.track(..., tracker="vigil_bytetrack.yaml")`: ByteTrack, high 0.25, low 0.1, new_track 0.5, buffer 120 frames (about 10 s at 12 fps), match 0.8, fuse_score True | vigil_bytetrack.yaml |
| Fall | Rules: FALL_DETECTOR_V4 (torso angle: up < 40°, down ≥ 55°, aspect ratio fallbacks 1.0/1.8), FALL_V5 (hip drop and flatness as fractions of the person's own standing height, FLAT_HIP 0.17), FALL_V43 (furniture zones, so ending up seated on a bed or couch counts as "resting"), `FALL_CONFIRM_SEC=2.5`, `FALL_COOLDOWN_SEC=30`, `FLOOR_ALERT_S=60` long-lie alert, BED_EXIT/BED_SITUP, a detector per track (FALL_V44) | activity_monitor.py:822-1166 |
| Appearance re-ID | **DINOv2 ViT-S/14 (general self-supervised features, not trained for re-ID)** on 256×256 body crops, 384-d, FP16 on CUDA. Falls back to MobileNetV3-Small. Per-person gallery with pinned corrections, thresholds learned from the gallery, and a household whitening model (ADAPT_V1) | vigil_reid.py |
| Face ID | **OpenCV YuNet detector + SFace (MobileFaceNet) recognizer**, not InsightFace. `MIN_FACE_PX=22`, `MIN_SCORE=0.80`. On the Jetson's OpenCV 4.5.4 the face is found from the pose keypoints instead of YuNet | vigil_identity.py:55-110 |
| Facial cues | MediaPipe FaceLandmarker for yawning and PERCLOS. Not identity | vigil_face_service.py |
| Fusion | Log-likelihood-ratio fusion of appearance, face, body, height and walk. Gaussian priors per cue that get replaced once 12 or more examples exist, LLR clipped at ±3 | vigil_identity.py:38-47 |
| Gait | Cadence from heel strikes. Speed = stride length / stride time, where stride length comes from `step_length_ratio=0.41` × body scale in pixels → **not metric-calibrated to the floor** | activity_monitor.py:108, 2108-2141 |

---

# (a) Executive summary

**Three findings matter most:**
1. **The pose model runs in plain PyTorch.** Exporting it to a TensorRT FP16 engine is roughly a 3-5× inference speed-up on Orin Nano at the same accuracy (YOLO26n detection: 15.6 ms → 4.57 ms, mAP unchanged). That headroom pays for a bigger, more accurate pose model.
2. **There is a much better pose model.** YOLO26n-pose scores 56.9 COCO pose mAP against 50.4 for yolov8n-pose (+6.5) at the same 2.9-3.3 M parameters. YOLO26s-pose scores 62.9 (+12.5). YOLO27 is preview-only with no weights, so YOLO26 is the newest thing VIGIL can actually use.
3. **DINOv2 is a weak re-ID backbone.** A 2026 benchmark measured DINOv2 at only 0.4-4.7% mAP on zero-shot person re-ID, where re-ID-trained models scored up to 50-84%. VIGIL's household gallery and whitening hide part of this gap, but a purpose-trained re-ID embedding (OSNet-AIN or CLIP-ReID) is very likely to separate people better, especially across cameras.

**What the fall literature says about VIGIL's design:** real-world fall detection fails mostly on generalization (Le2i-trained F1 drops from 100 to 58.8 on real accident clips). The hardest part is recognising the *fallen* state, not the fall motion. Post-fall false alarms run 8-15% even two minutes after a fall. A rule front end, a small learned temporal model, and an explicit "fallen / recovered" state machine, measured on VIGIL's own homes, is the right architecture.

## Ranked: the 10 highest-impact changes

| # | Change | Expected gain | Effort | Risk | Testable this weekend? |
|---|---|---|---|---|---|
| 1 | **Export the pose model to TensorRT FP16** (`.engine`) and load the engine instead of `.pt` | 3-5× faster pose inference (≈15-23 ms → ≈4-8 ms). Frees GPU and CPU time for re-ID and face work and keeps 12 fps when two or more people are in view. No accuracy change at FP16 | Low: one export command on the Jetson plus the existing env var | Low. An engine is tied to the device and TensorRT version, so it must be rebuilt after a JetPack upgrade | **Yes**: pose_compare with `A.pt B.engine` |
| 2 | **Switch to YOLO26 pose** (n first, then s): `yolo26n-pose` → `yolo26s-pose` as an engine | +6.5 AP (n) or +12.5 AP (s) over yolov8n-pose. Expect better keypoints on lying, partly hidden and far-away people, which is what the fall rules depend on | Low-medium: needs ultralytics ≥ 8.4.0 on the Jetson (Python and JetPack compatibility **[unverified]**) | Medium. Fall thresholds were tuned on v8n keypoints, so any switch must go through fall_lab replays | **Yes**: pose_compare on recorded fall clips |
| 3 | **Replace DINOv2 with a re-ID-trained embedder.** Try OSNet-AIN x1_0 trained on MSMT17 (2.2 M params, 0.98 GFLOPs) and CLIP-ReID ViT-B/16 MSMT17 (MIT license) | Better same-person vs other-person separation, most of all across cameras and viewpoints. In the 2026 benchmark DINOv2 scored 0.4-4.7% re-ID mAP vs 50-84% for re-ID models in their domain | Medium: new Embedder backend. Gallery must be re-embedded (pinned corrections remain valid as labels if the crops are re-run) | Medium. New model files must be approved under rule 4. Offline A/B first | **Partly**: record identity-lab crops locally and compare backbones offline (section d) |
| 4 | **Add an explicit post-fall state machine:** fall → fallen (on the floor, outside furniture zones) → recovered (stood up) or long-lie. Plus duplicate-alert suppression tied to the floor episode, not just a 30 s cooldown | Fewer repeat and post-fall false alerts (literature: 8-15% FP rate more than 2 min after a fall). Separates "fell and got up" (a useful family notification) from "still on the floor" (urgent) | Low-medium: VIGIL already has FLOOR_ALERT_S, FALL_EPISODE_V1 and re-arm logic, so this is formalising them | Low, provided the long-lie path is never suppressed (safety rule 5) | **Yes**: add fall-and-get-up and floor-sitting trials to fall_lab |
| 5 | **Small learned temporal fall model** (1D-TCN or GRU, about 50k params, under 1 ms) on 3 s windows of normalised keypoints, used as a *second opinion* on rule candidates | Typical published hybrid and learned skeleton models reach about 0.9 F1 in-domain. The main gain for VIGIL is fewer false alarms from deliberate lying down, sitting on the floor and bending | Medium-high: needs training data (OmniFall staged sets with permissive licences, plus VIGIL's own fall_probes) | Medium. Must not veto the long-lie path. Ship it shadow-only (logged, not used) first | **Data collection: yes.** Training: after the weekend |
| 6 | **Tracker: try BoT-SORT with ReID and `gmc_method: none`** against the current ByteTrack. Keep buffer 120 | Fewer ID switches when people cross or pass behind furniture, which means fewer identity relinks and fewer "fall detector restarts" per track. VIGIL's camera is fixed, so camera-motion compensation only costs CPU | Low: one yaml file | Low-medium. `model: auto` uses the detector's own features. Whether this works with *pose* models is **[unverified]** | **Yes**: add ID-switch counting to pose_compare |
| 7 | **Face ID quality gating and higher-resolution head crops.** Take head crops from the full-resolution 2K frame, raise the face-size floor for *decisions* to about 32-40 px (keep 22 px as weak evidence), weight by quality. Later, consider AdaFace R18/R50 | Low-res faces are where face matching fails (TinyFace rank-1 is about 63-72% even for the best large models). Fewer wrong names from tiny faces | Low (gating) / medium (new model) | Low. AdaFace weights come from datasets with research-only terms **[licence check needed]** | **Yes**: identity_lab logs face width vs correctness |
| 8 | **Metric gait: floor-plane calibration plus walking-bout gating.** A homography from 4 measured floor points per camera, speed from hip-midpoint (centre of mass) travel over straight bouts of at least 2.1 m, weekly medians | Walking speed in real m/s, comparable across cameras. Single-camera methods reach ICC 0.96-0.99 against GAITRite in clinical setups. The clinically meaningful change (MCID) is 0.1 m/s | Medium (app step for calibration + code) | Low | **Partly**: walk a taped 4 m line in the lab and compare |
| 9 | **Jetson reliability:** a sustained power mode (25 W on Super, not MAXN_SUPER), tegrastats thermal and throttle logging, a systemd watchdog on the inference loop (fps heartbeat), automatic engine rebuild after an update | Fewer silent slowdowns and hangs. MAXN_SUPER is officially "not meant for prolonged heavy workloads" | Low | Low | **Yes**: a 2-hour soak test while logging tegrastats |
| 10 | **Cloud: batch many homes per GPU.** One L4 VM (g2-standard-4, about $0.70/h on demand, $0.39-0.42/h spot) running pose engines for many 12-fps streams, decoding on the GPU | **[estimate]** On the order of 20-40 streams per L4 → about $13-25 per camera per month on demand. A CPU-only server would need about 7-10 ms per frame per core for YOLO26n-pose, which costs more per stream | Medium-high | Medium | No (architecture work) |

Also important for the business: **licensing.**
- Ultralytics YOLO models and code are **AGPL-3.0**. The VIGIL repository is public, so it currently complies. A closed-source commercial product would need an Ultralytics Enterprise licence. RTMPose/RTMO (MMPose) are Apache-2.0.
- InsightFace pretrained packs (`buffalo_l` and the like) are **non-commercial research only**, and since November 2025 `buffalo_l` needs a separate licence from the company. VIGIL's current SFace (Apache-2.0) is the commercially safe choice. Do not switch to `buffalo_l`.

---

# (b) Findings per question

## Q1. Pose estimation

### What exists by December 2026
- **YOLO26** (Ultralytics v8.4.0+, current default family). Changes include an optional NMS-free one-to-one head (`nms=False`), no Distribution Focal Loss (DFL), and Residual Log-Likelihood Estimation (RLE) for keypoints, which gives more accurate localisation. Licence AGPL-3.0 or Enterprise.
- **YOLO27**: preview only. "Weights, code, and package support are unavailable", launch expected early 2027. Preliminary pose mAP: n 61.0, s 66.6. **Not usable yet.**
- **YOLO11-pose, YOLOv8-pose**: older.

### COCO pose accuracy, 640 px (Ultralytics docs)

| Model | Pose mAP50-95 | mAP50 | Params |
|---|---|---|---|
| yolov8n-pose (VIGIL today) | 50.4 | 80.1 | 3.3 M |
| yolo11n-pose (current lab challenger) | 50.0 | 81.0 | 2.9 M |
| **yolo26n-pose** | **56.9** | 83.1 | 2.9 M |
| yolov8s-pose | 60.0 | 86.2 | 11.6 M |
| yolo11s-pose | 58.9 | 86.3 | 9.9 M |
| **yolo26s-pose** | **62.9** | 86.7 | 10.4 M |
| yolo26m-pose | 68.8 | 89.6 | 21.5 M |

So the current lab comparison (v8n vs 11n) is nearly a tie on paper (50.4 vs 50.0). **The lab should compare v8n vs 26n vs 26s.**

### Other families
- **RTMO** (one-stage, CVPR 2024, MMPose, Apache-2.0): COCO AP s 66.9 / m 70.1 / l 71.6. Latency hardly changes with the number of people (+0.1 ms from 1 to more than 10). Strong on crowds (CrowdPose l 73.2). CPU ONNX: s 48.7 ms.
- **RTMPose** (top-down, MMPose): t 67.1 / s 71.2 / m 75.3 AP at 256×192 with ground-truth boxes. With an RTMDet-nano detector, the full pipeline gets s 68.5 AP at 2.7 ms GPU (TensorRT FP16) and m 73.2 AP at 4.3 ms. Top-down cost grows with the number of people, but VIGIL homes have 1-3 people, so that is fine.
- **ViTPose / ViTPose+**, **Sapiens**: very accurate, but heavy (ViT backbones) for Orin Nano. Sapiens is far too heavy. ViTPose-S is available on Hugging Face (`usyd-community/vitpose-plus-small`). No Orin Nano numbers were found **[unverified]**.
- **MediaPipe Pose**: single-person by design, so it is not suited to multi-person homes.
- A 2026 indoor healthcare validation study (Vicon reference, healthy adult) used RTMO and YOLO26. It found 2D mAP of about 78-90%, lowest under low light with furniture occlusion, and little effect from mounting height between 1.8 and 2.2 m.

### Recommendation
1. **Pick YOLO26s-pose as a TensorRT FP16 engine** if the lab confirms it. On Orin Nano Super, detection-only YOLO26s at FP16 is 7.17 ms. **[estimate]** The pose head adds a little, so expect about 8-10 ms of pure inference, which is plenty at 12 fps. Fall back to YOLO26n-pose (about 4.5-6 ms) if the Jetson is a non-Super Orin Nano (GPU 624 MHz vs 1020 MHz) or runs several cameras.
2. Keep the Ultralytics API, because `model.track` works unchanged with `.engine` files. That is the lowest-effort path.
3. RTMO-s (Apache-2.0) is the best fallback if AGPL ever becomes a business problem. It needs an MMPose/ONNX/TensorRT integration of its own (more work).
4. **Avoid INT8 for pose at first.** For detection, YOLO26n INT8 drops mAP from 0.480 to 0.449 (and YOLO26m from 0.623 to 0.582) for less than 1 ms of gain. Keypoint precision is probably more sensitive **[unverified]**.

### Expected Orin Nano speed
Ultralytics benchmark, Orin Nano Super, inference only, detection models at 640:

| Model | PyTorch | TRT FP32 | TRT FP16 | TRT INT8 |
|---|---|---|---|---|
| YOLO26n | 15.60 ms | 7.53 ms | **4.57 ms** | 3.80 ms |
| YOLO26s | 22.83 ms | 13.60 ms | **7.17 ms** | 5.25 ms |
| YOLO26m | 44.43 ms | 28.19 ms | 13.59 ms | 9.30 ms |

On JetPack 7.2, YOLO26n is 23.12 ms in PyTorch and 3.80 ms as FP16. An independent YOLOv8n benchmark on Orin Nano agrees: 20.9 ms PyTorch vs 4.43 ms FP16. Pose models are slightly heavier than detection models (more FLOPs in the head). **[estimate]** Add +10-30%.

## Q2. Fall detection

### Datasets
- **OmniFall** (2025-26) unifies 8 staged datasets: CMDFall, UP-Fall, Le2i, GMDCSA24, CAUCAFall, EDF, OCCU and MCFD. That is 101 subjects and 29 views, plus **OF-ItW** (818 real accident clips from OOPS, test only) and **OF-Syn** (12,000 synthetic clips with varied age and body type).
  - 16 frame-level classes. The key split is *fall* vs *fallen* vs deliberate *lie_down* / *lying*, plus *stand_up*, *sit_down*, *kneel*, *crawl* and others.
  - Licences: Le2i CC BY-NC-SA 3.0, GMDCSA24 MIT, CAUCAFall CC BY 4.0, OOPS CC BY-NC-SA 4.0. Others were used with the authors' permission.
- **GMDCSA-24**: 81 fall and 79 ADL clips, 4 subjects.
- **URFD**: 30 falls and 40 ADL.

### Reported performance and the real-world gap
- Training on one staged set does not generalise: Le2i Fall F1 drops from 100 to **58.8** on real clips, UP-Fall from 72.9 to **16.9**. Training on all staged sets gives 61.2 Fall F1 and **39.4 Fallen F1**. Adding real data reaches 76.0 / 53.6. **The "fallen" state is the bottleneck.** Zero-shot multimodal LLMs often call fallen people "lying".
- A multi-source study (Nov 2026, 9 dataset families, leave-one-family-out): pose-based TCN reaches 0.802 macro AUROC zero-target vs 0.95-0.96 for video models (VideoMAE, InternVL). Few-shot personalisation (5 clips per class) helped the Pose-TCN by **+0.109 AUROC**. Recommendations from that paper:
  - track new fall transitions separately from continued floor occupancy (post-fall FP 8-15% beyond 2 min)
  - report sensitivity per event, time to first alert, false events per monitored hour and duplicate alerts
  - don't rely on a single threshold rule
- BioST-GCN (biomechanics + ST-GCN): 89.0% F1 in-domain on simulated data, but **35.9% F1 zero-shot on unseen subjects**. The simulation-to-reality gap is the main issue.
- A YOLOv8-pose + CNN-LSTM with 4 states (ADL / falling / lying / recovering) plus an FSM: about 0.91 F1 on its own test set (scripted falls). This validates the explicit "recovering" state design.
- A rule-only MoveNet system: URFD sensitivity 0.917 but specificity only **0.725**. Pure rules give false alarms.
- Unsupervised keypoints vs OpenPose under occlusion: F1 76.3 vs 56.0 (tiny test set). Occlusion is where keypoint quality matters most, which supports change #2.

### Recommendation for VIGIL (runs on Orin Nano, under 1 ms extra)
Keep the rules as the candidate generator, add a learned second opinion, and make the post-fall states explicit:
1. **Candidate:** the existing FALL_V4/V5/V43 logic, unchanged.
2. **Second opinion:** a 1D temporal conv net over the last 36 frames (3 s at 12 fps).
   - Input: 17 keypoints × (x, y, conf), centred on the hip midpoint and scaled by the person's own standing height H_ref (VIGIL already tracks this).
   - Add velocity channels and the torso angle.
   - About 3 conv layers × 64 channels, roughly 50k params, under 1 ms on CPU.
   - Classes: fall, lie_down (deliberate), sit_down, other.
3. **Fusion (safety-preserving):**
   - Rule fires and p_fall ≥ 0.3 → alert after FALL_CONFIRM_SEC, as today.
   - Rule fires and p_fall < 0.3 → hold. Alert only if the person is still "fallen" (on the floor, outside furniture zones, low motion) for ≥ 15-20 s.
   - **The FLOOR_ALERT_S long-lie path is never gated by the model.**
   - p_fall ≥ 0.9 without the rule → log only (shadow) until validated.
4. **Post-fall states:** `fallen` → `recovered` (stood up for at least FALL_REARM_STAND_S) or `long_lie`. A recovered fall sends a lower-urgency "fell and got up" notice. That is clinically useful, because falls with recovery predict future falls. One floor episode gives one alert, with no duplicates.
5. **Training data:**
   - Run the *same* pose engine over GMDCSA24 (MIT) and CAUCAFall (CC BY 4.0). Non-commercial sets (Le2i, OOPS) only for research evaluation.
   - Add VIGIL's own fall_probes, which are already saved as keypoints with no images.
   - Evaluate leave-one-dataset-out and on VIGIL lab trials held out.
   - Then personalise per home with a few labelled clips (the +0.109 AUROC finding).

**Near-fall and getting up:** no mature public video benchmark for near-falls was found **[gap]**. Practical proxies:
- a sudden hip-height drop or torso-angle spike that recovers within about 1 s (stumble)
- rapid sit-down from standing (an uncontrolled sit)
- bed exit at night (already BED_EXIT_V1)

Log these as trends, not alerts.

## Q3. Multi-object tracking

- **BoxMOT MOT17 benchmark (HOTA / IDF1):** BoT-SORT 69.7 / 82.3, BoostTrack 69.3 / 83.2, StrongSORT 68.1 / 80.8, Deep OC-SORT 68.0 / 80.5, ByteTrack 67.7 / 79.2, Hybrid-SORT 67.3 / 78.9, OC-SORT 66.4 / 77.9, and a newer "occluboost" 71.1 / 85.3. Re-ID-based trackers win on IDF1 (identity preservation), which is what VIGIL needs. BoxMOT is AGPL-3.0.
- **Ultralytics BoT-SORT defaults:** gmc_method `sparseOptFlow`, proximity_thresh 0.5, appearance_thresh 0.8, `with_reid: False`, `model: auto`. `auto` uses the native detector features, with a `yolo26n-cls.pt` fallback.
  - In code, the appearance gate is `emb_dist/2 > 1 - appearance_thresh` → rejected. So 0.8 means a cosine distance of at most 0.4.
  - Matching only uses appearance when IoU ≥ proximity_thresh.
- **track_buffer is in frames**, with no frame-rate scaling in current Ultralytics (`max_frames_lost = track_buffer`). VIGIL's 120 frames is 10 s only while the loop really runs at 12 fps. If fps drops to 6, it becomes 20 s. Fine, but worth knowing.
- **Indoor specifics.** Slow motion and long stillness make the Kalman model nearly static, so ByteTrack's IoU matching works well. Failures are:
  - long occlusion behind furniture
  - two people crossing
  - lying down, where the box shape changes drastically. IoU drops and the track restarts, which is VIGIL's FALL_V44 "detector per track" problem.

  OC-SORT's observation-centric re-update helps after occlusion. Re-ID helps with crossings.

**Recommendation:** test BoT-SORT with ReID (yaml in section c) against the current ByteTrack, counting ID switches and fragmentations per clip in pose_compare. Either way, keep VIGIL's own identity layer (RELINK_V1, IDENTITY_V8) as the source of truth for names. The tracker only needs to keep track IDs short-term stable.

## Q4. Person re-identification for a household

### Appearance embeddings
- **2026 benchmark** ("Person Re-ID in 2025: Supervised, Self-Supervised, and Language-Aligned"), mAP % on MSMT17 / Market / Duke / LaST / CelebReID:

  | Model | MSMT17 | Market | Duke | LaST | CelebReID |
  |---|---|---|---|---|---|
  | OSNet | 3.4 | 83.6 | 19.6 | 2.7 | 3.1 |
  | CLIP-ReID | 66.2 | 50.6 | 58.3 | 16.3 | 7.9 |
  | SigLIP2-384 | 4.6 | 6.0 | 8.4 | 14.0 | 15.3 |
  | **DINOv2-L14** | **0.4** | **1.4** | **0.9** | **4.7** | **3.8** |

  Conclusion: DINOv2 is weak for re-ID out of the box. Supervised models dominate their training domain. SigLIP2 is the most consistent on in-the-wild sets (LaST, CelebReID).
- **OSNet-AIN x1_0** (torchreid; 2.2 M params, 0.98 GFLOPs) trained on all of MSMT17: cross-domain Market R1/mAP 70.1/43.3, Duke 71.1/52.7. It is tiny and fast and designed for domain generalisation.
- **CLIP-ReID** (MIT licence; ViT-B/16 checkpoints for MSMT17, Market and others; MSMT17 86.7 mAP with re-ranking).
- **Clothes-changing re-ID:** the state of the art is DIFFER (EVA02-CLIP-L) with PRCC CC R1/mAP 68.5/64.7 and LTCC 58.2/31.6. That is still poor and heavy. For a household, **clothes change daily, so appearance should be a same-day cue.** Face, height, body shape and gait carry identity across days. VIGIL's design already does this. Make it explicit by decaying unpinned appearance-gallery entries overnight, or weighting today's entries higher.

### Face recognition
- VIGIL uses **SFace** (MobileFaceNet; 99.40% on the OpenCV eval, quantised 99.32%; Apache-2.0). Fine for a commercial product.
- Low-resolution faces are the real limit. On TinyFace (about 20×16 px), large ResNet models get rank-1 of ArcFace 63-65%, ARoFace about 67-68%, DArFace about 68-69%, **AdaFace R100 WebFace12M 72.3%**.
- AdaFace code is MIT, but the weights are trained on WebFace4M/12M or MS1M **[licence of the weights not stated; datasets are research-oriented]**.
- InsightFace model packs are non-commercial only.
- **[estimate]** How many pixels does a face get? A Tapo 2K camera (2560 px wide) with about a 100° horizontal field of view puts about 270 px per metre at 4 m. A 15 cm face is then about 40 px at 4 m and about 27 px at 6 m, **but only if crops come from the full 2K frame.** If the relay or pipeline downscales (for example to 1280 or 640 wide), faces shrink 2-4× and fall below SFace's useful range. **Check what resolution the pipeline actually decodes.**

### Gait recognition
- **OpenGait (2024):** silhouette models GaitBase / DeepGaitV2 reach Gait3D rank-1 60.1 / 66.8 (in the wild, 22-layer DeepGaitV2 72.8) and GREW 60.1 / 69.3. The paper says skeleton-only methods "usually perform unsatisfactorily" because they lack body shape.
- **In-home evidence:** Edinburgh 2025 put an RGB-D camera and a Jetson Nano in 7 homes with 10 older adults. ST-GCN on gait graphs recognised household members with **F1 about 0.93-0.94** (mean about 32 usable walking clips per person). For a closed set of 2-4 people, a small skeleton-gait embedding is useful evidence even though it fails on open-set benchmarks.

### Fusion and what to share between cameras in one home
VIGIL's LLR fusion with learned per-cue distributions is the right structure. Cue by cue:

| Cue | Transfers across cameras? | How to share |
|---|---|---|
| Face embedding | **Yes**: largely invariant to camera and viewpoint once aligned | Share a single per-person face gallery across all cameras in the home |
| Height (metres) | **Yes, if calibrated per camera** (needs a floor homography or known camera height) | Share in metres, not pixels |
| Body proportions (bone-length ratios) | Mostly. Ratios are scale-free, but foreshortening varies with viewpoint | Share, with a wider variance for cross-camera matches |
| Gait (cadence, normalised stride) | Cadence yes. Stride only if metric | Share cadence. Stride only after calibration |
| Appearance (re-ID) | **Same day, partly.** Colour and lighting differ by camera. Re-ID-trained models handle viewpoint much better than DINOv2 | Share today's entries across cameras, keep per-camera whitening, learn a per-camera-pair threshold from corrections |

Use a home-level identity service. One gallery per *home*, not per camera, fits the "Lals Home" grouping the owner asked for.

## Q5. Gait analysis from a single RGB camera

- **Validated example:** a monocular smartphone pipeline (2D → 3D lifting, skeleton fitted to known height) against GAITRite, in 44 older adults aged 65-91. Validity ICC 0.958-0.987, repeatability ICC 0.915-0.950. Mean bias up to about 2.5% for speed. Limits of agreement about −11% to +13% for speed and step length, about −5% to +7% for cadence and step time.
- **Minimum distance:** 2.1 m of walking for clinically reliable gait speed when computed from the centre of mass, 4.7 m from the leading foot. MCID 0.1 m/s.
- **3D lifting** (IMU/OpenSim reference, daily activities, healthy adults), joint-angle RMSE:

  | Model | RMSE |
  |---|---|
  | MotionAGFormer | 9.27° |
  | NVIDIA BodyTrack | 10.89° |
  | MMPose (RTMPose + lifting) | 11.04° |
  | MotionBERT | 12.28° |

  No single model wins every activity, and MotionAGFormer is the slowest. 3D lifting is not needed for speed or cadence. It is only worth it for joint angles (knee flexion, trunk sway).
- The healthcare camera validation (2026) found 3D error of 104-365 mm depending on camera and estimator. Metric 3D from RGB alone is unreliable. **Use floor-plane geometry for metres.**

**Recommendation:**
- Per-camera floor homography: four floor points with known distances, entered once at setup (for example, a 1 m square taped on the floor and tapped in the app).
- Project the ankle and hip midpoints to the floor to get metric speed.
- Accept a walking bout only when it is at least 2.1 m long and nearly straight, with one person and good keypoint confidence.
- Cadence comes from ankle-distance oscillation (already done).
- Report weekly medians and flag changes of 0.1 m/s or more against the person's own baseline.
- Replace `step_length_ratio=0.41` with the calibrated stride.

## Q6. Efficiency and reliability

### Jetson Orin Nano
- **Power modes:** Orin Nano 8 GB has 15 W (ID 0, default) and 7 W. The Super has 15 W (0), **25 W (1, default)** and MAXN_SUPER (2), which NVIDIA describes as "experimental … not meant for prolonged heavy workloads". Users report over-current throttling even at 15/25 W, so log it.
- Ultralytics recommends `sudo nvpmodel -m <max>` and `sudo jetson_clocks` for benchmarks, and jtop for monitoring. **For 24/7 use: 25 W (Super) or 15 W (non-Super). Skip jetson_clocks** so the clocks can scale down and thermal headroom is kept **[judgement]**.
- **DLA:** the Orin Nano has no DLA, so GPU only.
- **DeepStream:** the most efficient route for many streams (hardware decode and batching). A yolov8s-pose engine on AGX Orin runs 4.2 ms at batch 1 and 33.2 ms at batch 12 (about 360 frames/s). It is a big rewrite away from the Python pipeline, so it is not worth it for 1-2 cameras per Jetson.
- **Practical pipeline settings:**
  - Decode with GStreamer `nvv4l2decoder` instead of CPU OpenCV/FFmpeg **[unverified for the current relay path]**.
  - Run pose every frame at 12 fps, or drop to 6 fps when nobody moves (stillness), which saves power.
  - Run re-ID and face only when a track is new, unsure, or every N seconds. Never per frame.
  - Batch crops for re-ID (DINOv2 or OSNet) into one call.
  - Export the re-ID model to TensorRT as well. OSNet-AIN is tiny (0.98 GFLOPs).
- **Watchdogs:**
  - systemd `Restart=always`, `WatchdogSec=60` with `sd_notify` from the inference loop, or the existing heartbeat file checked by a timer.
  - Alert when the loop drops below 8 fps for 2 min, or when tegrastats reports throttling.
  - Rebuild the `.engine` automatically if loading fails after a JetPack or TensorRT change (engines are device- and version-specific).

### Cloud for several homes
- GCP g2-standard-4 (1× L4, 4 vCPU, 16 GB): **$0.70-0.80/h on demand, $0.39-0.48/h spot** (US regions).
- YOLO26n-pose TensorRT FP16 runs 0.45 ms per image on an RTX PRO 6000. **[estimate]** An L4 is several times slower, perhaps 1.5-3 ms. 12 fps × 20 streams = 240 frames/s, which is a few hundred ms of GPU per second: feasible, especially with batching. **The bottleneck will be video decode and Python.** Use NVDEC (the L4 has hardware decoders) and one process per GPU serving many streams with batching.
- CPU-only: YOLO26n-pose is 7.2 ms per image on 8 EPYC 9655 cores (ONNX Runtime) → about 140 frames/s per 8 cores → about 10 streams at 12 fps before decode. That is likely more expensive per stream than the L4 **[estimate]**.
- Cost per camera **[estimate]**: an L4 at about $0.70/h serving 20-40 cameras ≈ $0.018-0.035/h ≈ **$13-25 per camera per month** on demand, about half on spot. Spot can be pre-empted, though, which **conflicts with always-on fall safety**. Use on-demand or committed-use pricing for live inference.

## Q7. Low light, IR, privacy and 2025-2026 in-home studies

- **Low light:** pose accuracy collapses in genuinely dark RGB (ExLPose: CPN 68.8 AP well-lit → 11.5 AP low-light overall). Tapo IR night mode gives monochrome illuminated images instead of dark ones, which is much better, but COCO models are trained on colour.
  - **[unverified, no IR-specific pose benchmark found]** Expect lower keypoint confidence, especially for wrists and ankles.
  - Mitigations:
    - record night IR clips in the labs and measure keypoint confidence and fall recall separately
    - lower the pose confidence threshold slightly at night, or fine-tune with grayscale augmentation
    - avoid IR reflections (glass, glossy floors)
    - turn off the camera's own "smart" processing if it causes flicker
  - The 2026 healthcare camera validation found pose mAP lowest under low light with furniture occlusion.
- **Thermal and depth** are alternatives used in privacy-first products (for example the eHomeSeniors thermal dataset). They cost more hardware and are not needed now.
- **Privacy:** VIGIL already keeps no images in re-ID and face templates and stores fall replays as keypoints only. That matches what the Edinburgh in-home study (2025) found older adults and clinicians care about: privacy, stigma and no maintenance burden. That study also recommends tailoring reports to each profession, and notes that gait changes are not always negative, so interpretation should stay with clinicians.
- **2025-2026 in-home or indoor camera papers found:**
  - Edinburgh in-home gait study (7 homes)
  - "Evaluation Protocols and Validation for Cameras in Indoor Healthcare Monitoring" (2026, RTMO and YOLO26 against Vicon)
  - OmniFall
  - the multi-source fall transfer study (Nov 2026)
  - BioST-GCN sim-to-real
  - the unsupervised-keypoints occlusion study (2026)

  A JMIR Human Factors 2026 paper on camera monitoring acceptance came up in search, but its page could not be read **[unverified]**.

---

# (c) Exact recommended settings and commands

All commands run **on the Jetson** (inside the VIGIL folder, `~/passive-health-moniter`) unless noted.

### C1. Export pose engines (Jetson)
```bash
pip3 install -U "ultralytics>=8.4.0"     # needed for YOLO26; check Python/JetPack compatibility first
# FP16 engine of today's model (zero accuracy change, the safest first step)
yolo export model=yolov8n-pose.pt format=engine half=True imgsz=640 device=0
# YOLO26 candidates
yolo export model=yolo26n-pose.pt format=engine half=True imgsz=640 device=0
yolo export model=yolo26s-pose.pt format=engine half=True imgsz=640 device=0
```
Newer Ultralytics deprecates `half=True` in favour of `quantize=16`. Use `quantize=16` if `half` warns.

Optional, to try in the lab: a 16:9 rectangle, `imgsz=384,640`. It matches 2560×1440 better and cuts compute by about 40% **[estimate; validate keypoint accuracy]**.

Do not use `int8=True` or `dynamic=True` for production pose.

Switch the camera service with `Environment=VIGIL_POSE_MODEL=yolo26s-pose.engine` (the code passes the path straight to `YOLO()`). If you change the input size, export and run at the same `imgsz`: `model.track(frame, imgsz=640, ...)`.

### C2. Tracker configs

Keep the current ByteTrack file as the baseline. Candidate `vigil_botsort.yaml`:
```yaml
tracker_type: botsort
track_high_thresh: 0.25
track_low_thresh: 0.1
new_track_thresh: 0.5     # keep VIGIL's ghost filtering
track_buffer: 120         # frames; ~10 s at 12 fps
match_thresh: 0.8
fuse_score: True
gmc_method: none          # fixed camera: no motion compensation needed, saves CPU
proximity_thresh: 0.5
appearance_thresh: 0.8    # emb_dist/2 must be <= 0.2 (cosine distance <= 0.4)
with_reid: True
model: auto               # detector features; verify it works with pose models, else yolo26n-cls.pt
```
Also try `track_buffer: 180` (15 s), for someone who stays hidden behind a bed or furniture for a long time.

### C3. Fall fusion thresholds (starting values, tune in fall_lab)
- p_fall gate: 0.3 to accept a rule candidate immediately. Below that, require "fallen" for 15-20 s.
- Fallen state: hips within FLAT_HIP × H_ref of the floor line, outside bed and couch zones, mean keypoint speed < 0.05 × H_ref/s for at least 5 s.
- Recovered: standing (FALL_EPISODE_V1 upright test) for at least 3 s within 60 s of the fall.
- **FLOOR_ALERT_S stays at 60 s and is never model-gated.**
- One alert per floor episode, plus one "still on the floor" escalation at FLOOR_ALERT_S.

### C4. Identity
- Face: keep `MIN_FACE_PX=22` for weak evidence. Accept a face as decisive only when it is at least 36 px wide and the detector score is at least 0.85. Scale the face LLR weight by size (linear from 22 → 48 px).
- Re-ID candidates (export to ONNX/TensorRT FP16, input 256×128): torchreid `osnet_ain_x1_0` (MSMT17 combine-all, cosine) and CLIP-ReID ViT-B/16 MSMT17. Keep VIGIL's gallery-learned thresholds and household whitening (ADAPT_V1). Only the backbone changes.
- Decay unpinned appearance entries older than about 18 h (clothes change). Pinned corrections stay.

### C5. Jetson services
```bash
sudo nvpmodel -q                          # read the current mode
sudo nvpmodel -m 1                        # Orin Nano Super: 25 W (use -m 0 = 15 W on a non-Super)
sudo tegrastats --interval 5000 --logfile /home/$USER/passive-health-moniter/logs/tegrastats.log &
```
systemd unit additions for the camera service: `Restart=always`, `RestartSec=5`, `WatchdogSec=90`, with the loop calling `sd_notify("WATCHDOG=1")` every frame batch, or an external timer that checks heartbeat freshness.

---

# (d) What to add to the labs

### tools/pose_compare.py
- Accept `.engine` files and more than two models: `pose_compare.py yolov8n-pose.pt yolov8n-pose.engine yolo26n-pose.engine yolo26s-pose.engine`.
- Report **p50/p95 end-to-end ms** (pre, infer, post, track), not just fps. Also GPU temperature and throttle flags (read tegrastats).
- **Tracking metrics:** ID switches and fragmentations per clip. Count the number of distinct track IDs per real person in single-person clips (should be 1), and track restarts during the fall itself (the FALL_V44 problem).
- **Keypoint quality on hard frames:** mean confidence of hips, knees and ankles on frames labelled lying, occluded or night.
- `--tracker vigil_botsort.yaml` and `--imgsz 384,640` options.
- Decision rule, as today: switch only if falls caught ≥ baseline, ordinary activity left alone ≥ baseline, and end-to-end time keeps 12 fps.

### tests/fall_lab.py
New trials:
1. Fall then get up within 20 s (expect "fell and got up", one notice).
2. Fall and stay down 70 s (expect a fall alert, then a long-lie escalation, no duplicates).
3. Deliberately lie on the floor, like stretching (expect no fall alert, or a delayed fallen alert only after the long-lie window).
4. Sit on the floor.
5. Pick up an object or tie shoes.
6. Slow slide out of a chair.
7. Stumble and catch yourself (near-fall, expect a log entry, not an alert).
8. Fall partly behind the bed or a table.
9. Fall far from the camera.
10. Two people in the room, one falls.
11. **All of the above at night with IR**, lights off.

New metrics:
- sensitivity per event
- time to first alert (s)
- duplicate alerts
- **false alerts per hour** from a 2-hour "normal life" soak recording, with the lab flag on so nothing is sent

Save each trial's keypoints with its label in the OmniFall vocabulary (fall / fallen / lie_down / lying / sit_down / stand_up). That builds a training set for change #5.

### tests/identity_lab.py
- **Offline backbone benchmark:**
  - During the routine, save body crops locally (never packed or sent; delete after), or save embeddings from each candidate backbone in parallel.
  - Compute per backbone: same-person vs other-person ROC AUC and EER, rank-1 against the gallery, and **cross-camera** (gallery from camera A, query from camera B) and **cross-day** (gallery from yesterday's clothes) results.
  - Backbones: DINOv2-S (today), OSNet-AIN x1_0, CLIP-ReID ViT-B/16, and optionally SigLIP2.
- **Face:** log face width in px and match correctness. Plot accuracy against width to set the 36 px decision floor from real data. Record whether crops came from the full-resolution frame.
- **Gait/walk cue:** accuracy of the walk signature alone, per person.
- Multi-camera: run the routine so each person walks through the shared area of two cameras. Measure "same name on both cameras within N s".

### New: gait calibration check
Tape a 4 m straight line. Each person walks it 3 times at normal speed while someone times it with a stopwatch, or better, a phone video. Compare VIGIL's gait_speed_ms before and after floor-homography calibration. Target: bias under 5% and error under 0.1 m/s.

---

# (e) Sources

Pose
- Ultralytics YOLO26 docs (pose table, architecture, licence): https://docs.ultralytics.com/models/yolo26.md
- Ultralytics pose task page (YOLO26 pose table): https://docs.ultralytics.com/tasks/pose/
- YOLO11 pose table: https://docs.ultralytics.com/models/yolo11/
- YOLOv8 pose table: https://docs.ultralytics.com/models/yolov8/
- YOLO27 preview (no weights): https://docs.ultralytics.com/models/yolo27
- Ultralytics v8.4.0 release (YOLO26): https://community.ultralytics.com/t/new-release-ultralytics-v8-4-0/1747
- Ultralytics NVIDIA Jetson guide (Orin Nano Super benchmarks, power modes): https://docs.ultralytics.com/guides/nvidia-jetson/
- Ultralytics export arguments: https://docs.ultralytics.com/modes/export/
- YOLO26 paper: https://arxiv.org/abs/2509.25164
- Independent Orin Nano YOLOv8n benchmark: https://github.com/hokwangchoi/jetson-orin-nano-benchmarks
- RTMO (CVPR 2024): https://arxiv.org/abs/2312.07526
- RTMPose: https://arxiv.org/abs/2303.07399 ; code (Apache-2.0): https://github.com/open-mmlab/mmpose
- ViTPose+ small: https://huggingface.co/usyd-community/vitpose-plus-small
- Indoor healthcare camera validation (RTMO, YOLO26 vs Vicon, 2026): https://arxiv.org/pdf/2606.25284

Fall detection
- OmniFall: https://arxiv.org/abs/2505.19889 ; data: https://huggingface.co/datasets/simplexsigil2/omnifall
- Multi-source transfer and personalisation (Nov 2026): https://arxiv.org/pdf/2611.19156
- BioST-GCN sim-to-real: https://arxiv.org/abs/2511.14620
- Unsupervised keypoints under occlusion (2026): https://arxiv.org/pdf/2607.15400
- YOLOv8-pose + CNN-LSTM with recovery state: https://ecasp.ece.iit.edu/publications/2012-present/EIT2026_147.pdf
- MoveNet rule-based fall detection: https://arxiv.org/html/2401.01587v1
- GMDCSA-24: https://pmc.ncbi.nlm.nih.gov/articles/PMC11416611/

Tracking
- Ultralytics track mode docs: https://docs.ultralytics.com/modes/track/
- Default yamls: https://github.com/ultralytics/ultralytics/blob/main/ultralytics/cfg/trackers/botsort.yaml and .../bytetrack.yaml
- BoT-SORT gating code: https://github.com/ultralytics/ultralytics/blob/main/ultralytics/trackers/bot_sort.py
- ByteTrack lost-frame logic: https://github.com/ultralytics/ultralytics/blob/main/ultralytics/trackers/byte_tracker.py
- BoxMOT benchmark: https://github.com/mikel-brostrom/boxmot

Re-ID, face, gait
- Person Re-ID in 2025 benchmark (DINOv2 vs OSNet vs CLIP-ReID vs SigLIP2): https://arxiv.org/abs/2601.20598
- torchreid model zoo (OSNet-AIN cross-domain): https://kaiyangzhou.github.io/deep-person-reid/MODEL_ZOO
- CLIP-ReID (MIT): https://github.com/Syliz517/CLIP-ReID
- DIFFER clothes-changing re-ID: https://arxiv.org/pdf/2503.22912
- OpenCV SFace (Apache-2.0): https://github.com/opencv/opencv_zoo/blob/main/models/face_recognition_sface
- InsightFace licence statement: https://raw.githubusercontent.com/deepinsight/insightface/HEAD/README.md
- AdaFace: https://github.com/mk-minchul/AdaFace
- DArFace low-res face (TinyFace): https://arxiv.org/pdf/2505.08423v1
- OpenGait benchmark: https://arxiv.org/html/2405.09138v2
- Edinburgh in-home gait study (2025): https://homepages.inf.ed.ac.uk/rbf/PAPERS/lochheadaiih25.pdf

Gait measurement
- Monocular video vs GAITRite in older adults: https://pmc.ncbi.nlm.nih.gov/articles/PMC8263606/
- Minimum walking distance and MCID 0.1 m/s: https://pmc.ncbi.nlm.nih.gov/articles/PMC12229044/
- 3D pose estimators vs IMUs: https://arxiv.org/pdf/2510.02264

Hardware, cloud, low light
- NVIDIA Orin Nano power modes (r36.5): https://docs.nvidia.com/jetson/archives/r36.5/DeveloperGuide/SD/PlatformPowerAndPerformance/JetsonOrinNanoSeriesJetsonOrinNxSeriesAndJetsonAgxOrinSeries.html
- Over-current throttling report: https://forums.developer.nvidia.com/t/jetson-orin-nano-super-throttled-due-to-over-current-even-in-15w-25w-maxn-super/384062
- DeepStream YOLO-pose (trtexec on AGX Orin): https://github.com/YunghuiHsu/deepstream-yolo-pose
- GCP g2-standard-4 prices: https://sparecores.com/server/gcp/g2-standard-4 ; official: https://cloud.google.com/products/compute/pricing/accelerator-optimized
- ExLPose low-light pose: https://arxiv.org/pdf/2303.15410
- eHomeSeniors thermal dataset: https://www.ncbi.nlm.nih.gov/pmc/articles/PMC6832422/

## Could not verify
- YOLO26-**pose** latency on Orin Nano (only detection was benchmarked; pose estimated +10-30%).
- Whether `model: auto` BoT-SORT ReID works with pose models.
- Ultralytics ≥ 8.4 on the Jetson's JetPack and Python (OpenCV 4.5.4 suggests JetPack 5.x).
- Whether the Jetson is an Orin Nano Super.
- The resolution the pipeline decodes from the relay stream (this sets face pixel sizes).
- Licence of AdaFace pretrained weights.
- IR-specific pose accuracy numbers.
- The JMIR Human Factors 2026 acceptance paper (page empty when fetched).
- No public near-fall video benchmark was found.

## 2026-12-24: should a quick drop that ends sitting on the floor alert? (SEAT_SLIDE_V1)
Decision: yes, after 15 seconds, with wording that says it may have been on purpose.
- Sitting down is a common moment to fall: 12% of 227 falls filmed in long-term care (Robinovitch 2013, Lancet).
- Being unhurt does not mean being able to get up: 47% of 313 uninjured fallers could not after at least one fall (Tinetti 1993, JAMA).
- Alone and unable to rise, people over 90 used their alarm in 28 of 141 falls (Fleming 2008, BMJ), so waiting for them to ask is not safe.
- Real falls take about 0.6 s from the start of the descent to the hips landing (Choi 2015), but on our recordings sitting down on
  purpose was as quick. Speed alone cannot separate them.
- Against: false alerts wear families out, and one radar product waits at least 90 s. A longer wait is possible now that the
  standing height is remembered; the pilot's count of false alarms of this kind should decide, not a guess.
- Homes where people sit on the floor every day (common in India) will see more of these. Count them there first.

## 2026-12-25: which pose model (43 lab clips, one person, one room)
| Model | Falls (night) | Falls (day) | Seen while falling, night | Extra track ids, night + day | p95 ms, night / day |
|---|---|---|---|---|---|
| YOLOv8n (today) | 12/13 | 11/12 | 80% | 35 + 44 | 76 / 92 |
| YOLO26n engine | 11/13 | 12/12 | 60% | 33 + 52 | 67 / 76 |
| YOLO26s engine | 11/13 | 12/12 | 91% | 25 + 39 | 87 / 88 |
| **YOLO11m** (.pt, half) | **13/13** | **12/12** | **98%** | **12 + 7** | 90 / 105 |
| YOLO26m (.pt, half) | 13/13 | 12/12 | 96% | 26 + 24 | 88 / 104 |

Measured with rules c8101e7 and the live camera running at the same time. The m models ran in PyTorch; engines are several times
faster on this board (Ultralytics' Jetson guide; arXiv 2609.13551), hence tools/switch_model.py. An independent small test also
found YOLO11m surer about lying people than YOLO26m (0.89 against 0.61, 3 pictures).
