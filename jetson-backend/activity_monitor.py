# VIGIL_PERSON_DEDUP
def _iou(box_a, box_b):
    ax1, ay1, ax2, ay2 = box_a
    bx1, by1, bx2, by2 = box_b
    ix1, iy1 = max(ax1, bx1), max(ay1, by1)
    ix2, iy2 = min(ax2, bx2), min(ay2, by2)
    iw, ih = max(0, ix2 - ix1), max(0, iy2 - iy1)
    inter = iw * ih
    area_a = max(0, ax2 - ax1) * max(0, ay2 - ay1)
    area_b = max(0, bx2 - bx1) * max(0, by2 - by1)
    union = area_a + area_b - inter
    return inter / union if union > 0 else 0.0

def dedup_persons(persons_with_boxes, iou_thresh=0.5):
    """persons_with_boxes: list of (keypoints, box). Removes overlapping duplicates,
    keeping the larger-area detection (more likely the real, unobstructed one)."""
    if len(persons_with_boxes) <= 1:
        return persons_with_boxes
    persons_with_boxes = sorted(
        persons_with_boxes,
        key=lambda p: (p[1][2]-p[1][0]) * (p[1][3]-p[1][1]),
        reverse=True
    )
    kept = []
    for kp, box in persons_with_boxes:
        if all(_iou(box, kb) < iou_thresh for _, kb in kept):
            kept.append((kp, box))
    return kept

_recent_counts = []
def smoothed_person_count(raw_count, window=5):
    """Requires the count to be stable across the last `window` frames
    before trusting it — kills single-frame corruption spikes."""
    _recent_counts.append(raw_count)
    if len(_recent_counts) > window:
        _recent_counts.pop(0)
    if len(_recent_counts) < window:
        return min(_recent_counts) if _recent_counts else 0
    from collections import Counter
    return Counter(_recent_counts).most_common(1)[0][0]

"""
VIGIL Camera Pipeline v3 - Camera-First MVP
Works with RTSP camera or USB webcam (--source 0 for testing)
"""
import copy
import argparse, json, os, sys, time
try:                                    # LOG_FLUSH_V1: under systemd, print lines reach the journal at once
    sys.stdout.reconfigure(line_buffering=True)
except Exception:
    pass
from collections import deque
from datetime import datetime
import base64
import cv2, numpy as np, requests

try:
    from ultralytics import YOLO
except ImportError:
    print("ERROR: pip3 install ultralytics --break-system-packages")
    sys.exit(1)
# VIGIL_PERSON_HOOK
try:
    from person_hook import vigil_track_persons, reload_known_persons
    reload_known_persons()  # VIGIL_PERSON_STARTUP — load named persons immediately
except Exception as _ph_err:
    print(f"[WARN] person_hook import failed: {_ph_err}")
    def vigil_track_persons(*a, **k): return None
    def reload_known_persons(): pass


try:
    from person_tracker import PersonTracker
    PERSON_TRACKING = True
except ImportError:
    PERSON_TRACKING = False
    print("[WARN] person_tracker.py not found — single-person mode")

DEFAULT_SERVER     = "http://localhost:5001"
# MODEL_CHECK_V1: the pose model can be switched (e.g. yolo11n-pose.pt) only after
# tools/pose_compare.py shows it does at least as well on the fall lab's own clips.
MODEL_PATH         = os.environ.get("VIGIL_POSE_MODEL", "yolov8n-pose.pt")
CONF_THRESHOLD     = 0.25
ID_MIN_CONF        = 0.62   # GHOST_FILTER_V1: below this, a box must move to count as a person
TARGET_FPS         = 12
HEARTBEAT_SEC      = 30
CAMERA_SYNC_SEC    = 20
STILLNESS_ALERT_MIN= 90
ACTIVE_HOURS_START = 7
ACTIVE_HOURS_END   = 22
STATE_DEBOUNCE_SEC = 8
ABSENT_TIMEOUT_SEC = 15
FALL_CONFIRM_SEC   = 2.5
FALL_COOLDOWN_SEC  = 30

KP_NOSE=0; KP_LS=5; KP_RS=6; KP_LE=7; KP_RE=8
KP_LW=9; KP_RW=10; KP_LH=11; KP_RH=12; KP_LA=15; KP_RA=16

class ServerClient:
    def __init__(self, base_url):
        self.base = base_url.rstrip("/")
        self.session = requests.Session()
        self.session.headers.update({
            'X-VIGIL-Key': os.environ.get('VIGIL_API_KEY', ''),
            'Content-Type': 'application/json',
        })
        self.backoff = 1
        self.resident_height_cm = 170.0
        self.step_length_ratio = 0.41   # calibrated per resident
        self.resident_name = ""
        self.resident_pid = None   # HOME_RESIDENT_V1
        self._last_config = 0
        self.room_id = 'room_1'

    def _post(self, path, payload, timeout=5):
        try:
            r = self.session.post(f"{self.base}{path}", json=payload, timeout=timeout)
            if r.status_code == 200:
                self.backoff = 1; return True
        except Exception as e:
            print(f"[SERVER] {path} failed: {e}")
        self.backoff = min(self.backoff * 2, 60)
        return False

    def sync_camera(self, payload): self._post("/sync/camera", payload)

    def activity_event(self, activity, started_at, ended_at=None, duration_s=None):
        self._post("/activity/event", {
            "activity": activity,
            "started_at": started_at,
            "ended_at": ended_at,
            "duration_s": duration_s,
            "room_id": self.room_id,
        })

    def heartbeat(self, person_present: bool, fps: float,
                  camera_mode: str, person_count: int = 0):
        self._post("/camera/heartbeat", {
            "person_present": person_present,
            "person_count": person_count,
            "fps": round(fps, 1),
            "camera_mode": camera_mode,
            "room_id": self.room_id,
        })

    def alert_fall(self, hip_drop_pct: float, torso_angle: float, message: str = "Fall detected by camera"):
        self._post("/alert/fall", {
            "detected_at": datetime.now().isoformat(),
            "hip_drop_pct": hip_drop_pct,
            "torso_angle": torso_angle,
            "message": message,
            "resident_name": self.resident_name,
            "room_id": self.room_id,
        })

    def alert_stillness(self, duration_s):
        self._post("/alert/stillness", {"duration_s": duration_s})

    def post_snapshot(self, frame):
        """Post a compressed JPEG snapshot every 2 seconds for live view."""
        try:
            import cv2
            _, buf = cv2.imencode('.jpg', frame, [cv2.IMWRITE_JPEG_QUALITY, 40])
            b64 = base64.b64encode(buf).decode('utf-8')
            self._post("/camera/snapshot/post", {"frame": b64}, timeout=3)
        except Exception:
            pass

    def refresh_heights(self):
        """HEIGHT_PER_PERSON_V1: each named person's real height, if set in the app."""
        now = time.time()
        if now - getattr(self, "_last_heights", 0.0) < 60:
            return
        self._last_heights = now
        try:
            r = self.session.get(f"{self.base}/persons", timeout=5)
            if r.status_code == 200:
                rows = r.json()
                rows = rows.get("persons", rows) if isinstance(rows, dict) else rows
                self.person_heights = {p["id"]: float(p["height_cm"]) for p in rows
                                       if isinstance(p, dict) and p.get("height_cm")}
        except Exception:
            pass

    def refresh_config(self):
        self.refresh_heights()
        now = time.time()
        if now - self._last_config < 300: return
        self._last_config = now
        try:
            r = self.session.get(f"{self.base}/config", timeout=5)
            if r.status_code == 200:
                cfg = r.json()
                self.resident_height_cm = float(cfg.get("resident_height_cm") or 170)
                self.step_length_ratio = float(cfg.get("step_length_ratio") or 0.41)
                self.resident_name = cfg.get("resident_name") or ""
                self.resident_pid = cfg.get("resident_person_id") or None
        except Exception as e:
            print(f"[SERVER] config fetch failed: {e}")

class Calibrator:
    def __init__(self):
        self.max_body_px = deque(maxlen=300)


    def _cadence_from_count(self, window_s=10.0, min_strikes=4):
        """Steps per minute from strike count over a wall-clock window.

        Independent of frame rate. Returns None when there is not enough
        recent evidence, so a stale value is never reported as current.
        """
        import time as _t
        now = _t.time()
        recent = [x for x in self._strike_times if now - x <= window_s]
        if len(recent) < min_strikes:
            return None
        span = recent[-1] - recent[0]
        if span < 1.0:
            return None
        # len(recent)-1 intervals across span seconds
        spm = (len(recent) - 1) / span * 60.0
        if spm < 40.0 or spm > 180.0:
            return None
        return round(spm, 1)

    def update(self, nose_y, ankle_y, ok):
        if ok and ankle_y > nose_y:
            self.max_body_px.append(ankle_y - nose_y)

    def px_to_m(self, height_cm):
        if not self.max_body_px: return 0.005
        body_px = float(np.percentile(list(self.max_body_px), 90))
        return (height_cm / 100.0) / body_px if body_px > 0 else 0.005

class GaitTracker:
    def __init__(self, fps):
        self.fps = fps
        self._lc, self._rc = [], []
        self._strike_times = []   # wall-clock times of accepted strikes
        self._l_times = []   # wall-clock times, left strikes
        self._r_times = []   # wall-clock times, right strikes
        self._l_last_strike_t = 0.0
        self._r_last_strike_t = 0.0
        self._l_ratio_hist = []
        self._r_ratio_hist = []
        self._l_last_strike = -9999
        self._r_last_strike = -9999
        self._jitter_rejected = 0
        self._l_last_strike = -9999   # frame idx of last accepted L strike
        self._r_last_strike = -9999   # frame idx of last accepted R strike
        self._jitter_rejected = 0     # diagnostic counter
        self._lin, self._rin = False, False
        self._strides = deque(maxlen=20)
        self._lw = deque(maxlen=int(4*fps))
        self._rw = deque(maxlen=int(4*fps))
        self._widths = deque(maxlen=30)
        self._cadence_hist = deque(maxlen=int(30*fps))
        self._stride_count = 0
        self.cadence_spm = 0.0
        self.asymmetry_pct = 0.0
        self.stride_variability = 0.0
        self.arm_swing_asymmetry = 0.0
        self.step_width_px = 0.0
        self.cadence_variability = 0.0

    def _get(self, kp, idx):
        if kp[idx, 2] >= CONF_THRESHOLD:
            return kp[idx, 0], kp[idx, 1]
        return None

    def update(self, kp, frame_idx, frame_h):
        la = self._get(kp, KP_LA); ra = self._get(kp, KP_RA)
        lh = self._get(kp, KP_LH); rh = self._get(kp, KP_RH)
        lw = self._get(kp, KP_LW); rw = self._get(kp, KP_RW)
        le = self._get(kp, KP_LE); re = self._get(kp, KP_RE)

        # Tracks whether a heel-strike (new stride) was actually observed this
        # call. cadence_spm is recomputed below whenever enough stride history
        # exists, but _cadence_last_updated must only advance on a genuine new
        # stride — otherwise a person standing still (still detected every
        # frame, but not walking) makes an old cadence look perpetually fresh.
        new_stride = False

        if la and lh:
            _s = self._get(kp, KP_LS)
            _torso = abs(lh[1]-_s[1]) if _s else 0
            if _torso > 20:
                _ratio = (la[1]-lh[1]) / _torso
                self._l_ratio_hist.append(_ratio)
                if len(self._l_ratio_hist) > 15:
                    self._l_ratio_hist = self._l_ratio_hist[-15:]
                # Heel strike = local maximum of leg extension. Prominence
                # threshold adapts to this person's observed range, because
                # the absolute ratio shifts with camera distance and angle.
                if len(self._l_ratio_hist) >= 5:
                    _h = self._l_ratio_hist
                    _a, _b, _c = _h[-3], _h[-2], _h[-1]
                    _rng = max(_h) - min(_h)
                    _prom = max(0.015, _rng * 0.25)
                    _is_peak = (_b > _a) and (_b > _c) and (_b - min(_a, _c)) >= _prom
                    _now_t = __import__('time').time()
                    # Physiological refractory: one foot cannot strike
                    # twice within 0.70s. Wall-clock, so frame-rate
                    # assumptions cannot corrupt it.
                    if _is_peak and (_now_t - self._l_last_strike_t) >= 0.70:
                        self._l_last_strike_t = _now_t
                        self._l_last_strike = frame_idx
                        self._lc.append(frame_idx)
                        self._strike_times.append(__import__('time').time())
                        if len(self._strike_times) > 60:
                            self._strike_times = self._strike_times[-60:]
                        self._lin = True
                        self._l_times.append(_now_t)
                        if len(self._l_times) > 30:
                            self._l_times = self._l_times[-30:]
                        if len(self._l_times) >= 2:
                            # Real elapsed seconds. No fps term.
                            t = self._l_times[-1] - self._l_times[-2]
                            if 0.4 <= t <= 2.5:
                                self._strides.append(t); self._stride_count += 1
                                new_stride = True
                        if len(self._lc) > 20:
                            self._lc = self._lc[-10:]
                        if frame_idx % 3 == 0:
                            _dbg_print(f"[STRIKE_L] ratio={_b:.3f} prom={_prom:.3f} "
                                  f"range={_rng:.3f} strides={len(self._strides)}")
                    elif _is_peak:
                        self._jitter_rejected += 1

        if ra and rh:
            _s = self._get(kp, KP_RS)
            _torso = abs(rh[1]-_s[1]) if _s else 0
            if _torso > 20:
                _ratio = (ra[1]-rh[1]) / _torso
                self._r_ratio_hist.append(_ratio)
                if len(self._r_ratio_hist) > 15:
                    self._r_ratio_hist = self._r_ratio_hist[-15:]
                # Heel strike = local maximum of leg extension. Prominence
                # threshold adapts to this person's observed range, because
                # the absolute ratio shifts with camera distance and angle.
                if len(self._r_ratio_hist) >= 5:
                    _h = self._r_ratio_hist
                    _a, _b, _c = _h[-3], _h[-2], _h[-1]
                    _rng = max(_h) - min(_h)
                    _prom = max(0.015, _rng * 0.25)
                    _is_peak = (_b > _a) and (_b > _c) and (_b - min(_a, _c)) >= _prom
                    _now_t = __import__('time').time()
                    # Physiological refractory: one foot cannot strike
                    # twice within 0.70s. Wall-clock, so frame-rate
                    # assumptions cannot corrupt it.
                    if _is_peak and (_now_t - self._r_last_strike_t) >= 0.70:
                        self._r_last_strike_t = _now_t
                        self._r_last_strike = frame_idx
                        self._rc.append(frame_idx)
                        self._strike_times.append(__import__('time').time())
                        if len(self._strike_times) > 60:
                            self._strike_times = self._strike_times[-60:]
                        self._rin = True
                        self._r_times.append(_now_t)
                        if len(self._r_times) > 30:
                            self._r_times = self._r_times[-30:]
                        if len(self._r_times) >= 2:
                            # Real elapsed seconds. No fps term.
                            t = self._r_times[-1] - self._r_times[-2]
                            if 0.4 <= t <= 2.5:
                                self._strides.append(t); self._stride_count += 1
                                new_stride = True
                        if len(self._rc) > 20:
                            self._rc = self._rc[-10:]
                        if frame_idx % 3 == 0:
                            _dbg_print(f"[STRIKE_R] ratio={_b:.3f} prom={_prom:.3f} "
                                  f"range={_rng:.3f} strides={len(self._strides)}")
                    elif _is_peak:
                        self._jitter_rejected += 1

        if len(self._strides) >= 6:
            arr = np.array(self._strides)
            m = np.mean(arr)
            self.stride_variability = float(np.std(arr, ddof=1)/m*100) if m > 0 else 0.0
            # Prefer counting strikes against wall-clock time; fall back to
            # the interval formula when the count window lacks data.
            _cc = self._cadence_from_count() if hasattr(self, '_cadence_from_count') else None
            if _cc is not None:
                self.cadence_spm = _cc
            else:
                _iv = 120.0/m if m > 0 else 0.0
                self.cadence_spm = round(_iv, 1) if 40.0 <= _iv <= 180.0 else None
            if new_stride:
                self._cadence_last_updated = __import__('time').time()
                self._hip_peaks = []  # primary method succeeded — clear stale fallback state
                if self.cadence_spm is not None:
                    self._cadence_hist.append(self.cadence_spm)

        if len(self._cadence_hist) >= 30:
            arr = np.array(self._cadence_hist)
            m = np.mean(arr)
            self.cadence_variability = float(np.std(arr, ddof=1)/m*100) if m > 0 else 0.0

        if len(self._lc) >= 3 and len(self._rc) >= 3:
            lr = np.diff(self._lc[-4:])/self.fps
            rr = np.diff(self._rc[-4:])/self.fps
            if len(lr) and len(rr):
                lm, rm = np.mean(lr), np.mean(rr)
                total = lm+rm
                self.asymmetry_pct = float(abs(lm-rm)/total*100) if total > 0 else 0.0

        if lw and le: self._lw.append(lw[1]-le[1])
        if rw and re: self._rw.append(rw[1]-re[1])
        if len(self._lw) >= 20 and len(self._rw) >= 20:
            la_a = float(np.ptp(self._lw)); ra_a = float(np.ptp(self._rw))
            total = la_a+ra_a
            self.arm_swing_asymmetry = float(abs(la_a-ra_a)/total*100) if total > 0 else 0.0

        if la and ra and frame_h > 0:
            lat = abs(la[0]-ra[0])
            norm = (lat/frame_h)*100
            if 1.0 <= norm <= 40.0:
                self._widths.append(norm)
                if len(self._widths) >= 5:
                    self.step_width_px = float(np.median(self._widths))

        # Hip oscillation fallback — estimates cadence from lateral hip sway
        # when heel contact detection fails (low ankle confidence)
        if lh is not None and rh is not None:
            hip_mid_x = (lh[0] + rh[0]) / 2
            if not hasattr(self, '_hip_x_hist'):
                self._hip_x_hist = deque(maxlen=int(8 * self.fps))
                self._hip_peaks = []
                self._last_peak_dir = 0
            self._hip_x_hist.append(hip_mid_x)
            if len(self._hip_x_hist) >= int(2 * self.fps):
                arr = list(self._hip_x_hist)
                mid = len(arr) // 2
                left_avg = sum(arr[:mid]) / mid
                right_avg = sum(arr[mid:]) / (len(arr) - mid)
                # Detect direction change = one step
                current_dir = 1 if arr[-1] > arr[-2] else -1
                if hasattr(self, '_last_peak_dir') and current_dir != self._last_peak_dir:
                    self._last_peak_dir = current_dir
                    now_frame = frame_idx
                    self._hip_peaks.append(now_frame)
                    if len(self._hip_peaks) >= 3:
                        # Two direction changes = one full stride
                        intervals = [
                            (self._hip_peaks[i] - self._hip_peaks[i-2]) / self.fps
                            for i in range(2, len(self._hip_peaks))
                            if 0.8 <= (self._hip_peaks[i] - self._hip_peaks[i-2]) / self.fps <= 2.0
                        ]
                        # Previously only fired once (while cadence_spm==0.0) and never
                        # touched _cadence_last_updated, so a fallback-derived cadence
                        # could never pass the payload's freshness check and was always
                        # reported as None despite gait.cadence_spm holding a value.
                        if intervals:
                            avg_stride = sum(intervals) / len(intervals)
                            _c = 120.0 / avg_stride if avg_stride > 0 else 0.0
                            # Reject physiologically impossible cadence rather
                            # than writing garbage. Adult walking is 90-120 spm.
                            self.cadence_spm = round(_c, 1) if 40.0 <= _c <= 180.0 else None
                            self._cadence_last_updated = __import__('time').time()
                        if len(self._hip_peaks) > 20:
                            self._hip_peaks = self._hip_peaks[-10:]

class BedExitDetector:
    """BED_EXIT_V1 -- getting up from a bed or sofa zone at night."""

    NIGHT_START = 22
    NIGHT_END = 6
    REST_MIN_S = 60.0       # lying in a zone at least this long first
    LYING_ASPECT = 0.90     # skeleton box wider than tall
    UPRIGHT_ASPECT = 0.65   # clearly standing
    UPRIGHT_HOLD_S = 3.0    # standing must persist, not flicker
    COOLDOWN_S = 600.0
    TEST_FLAG = "/dev/shm/vigil_bedexit_test"

    def __init__(self, fall):
        self.fall = fall
        self.rest_since = None
        self.rested_s = 0.0
        self.upright_since = None
        self.last_alert = 0.0

    def _active_window(self):
        if os.path.exists(self.TEST_FLAG):
            return True
        if os.environ.get("VIGIL_BED_EXIT_ALWAYS") == "1":
            return True          # hospital bed: getting up matters at any hour
        h = time.localtime().tm_hour
        return h >= self.NIGHT_START or h < self.NIGHT_END

    def _reset(self):
        self.rest_since = None
        self.rested_s = 0.0
        self.upright_since = None
        self._situp_since = None
        self._situp_sent = False

    def update(self, kp, frame_shape, client):
        if not getattr(self.fall, "_zones", None) or not self._active_window():
            self._reset()
            return
        try:
            pts = kp[kp[:, 2] >= CONF_THRESHOLD]
        except Exception:
            return
        if len(pts) < 5:
            return                      # brief loss of pose keeps the state
        w = float(pts[:, 0].max() - pts[:, 0].min())
        h = float(pts[:, 1].max() - pts[:, 1].min())
        if h < 10.0:
            return
        aspect = w / h
        now = time.time()
        if now - getattr(self, "_dbg_t", 0.0) > 2.0:
            self._dbg_t = now
            _dbg_print("[BED_DBG] a=%.2f zone=%s rest=%.0f upright_for=%s h=%.0f pts=%d" % (
                aspect, self.fall._in_zone(pts, frame_shape), self.rested_s,
                ("%.1f" % (now - self.upright_since)) if self.upright_since else "-",
                h, len(pts)))

        # BED_SITUP_V1: after a real rest, sitting upright on the bed for 3 s
        # is the moment before standing. Warn once per rest.
        _ang = self.fall._torso_deg(kp)
        if (_ang is not None and _ang < 35.0 and self.rest_since is not None
                and self.rested_s >= self.REST_MIN_S
                and self.fall._in_zone(pts, frame_shape)):
            if getattr(self, '_situp_since', None) is None:
                self._situp_since = now
            elif now - self._situp_since >= 3.0 and not getattr(self, '_situp_sent', False):
                self._situp_sent = True
                try:
                    client._post('/alert/bed_sitting', {'rested_s': round(self.rested_s, 1)})
                except Exception:
                    pass
                print('[BED_SITUP] sitting up after resting %.0f s' % self.rested_s, flush=True)
            return
        self._situp_since = None
        if aspect >= self.LYING_ASPECT and self.fall._in_zone(pts, frame_shape):
            if self.rest_since is None:
                self.rest_since = now
            self.rested_s = now - self.rest_since
            self.upright_since = None
            return

        if aspect <= self.UPRIGHT_ASPECT:
            if self.rest_since is None or self.rested_s < self.REST_MIN_S:
                self._reset()           # upright without a real rest first
                return
            if self.upright_since is None:
                self.upright_since = now
            if now - self.upright_since < self.UPRIGHT_HOLD_S:
                return
            if now - self.last_alert > self.COOLDOWN_S:
                self.last_alert = now
                try:
                    client._post("/alert/bed_exit", {"rested_s": round(self.rested_s, 1)})
                except Exception:
                    pass
                print("[BED_EXIT] up after resting %.0f s" % self.rested_s, flush=True)
            self._reset()
        # sitting on the edge (between the two thresholds) keeps the state


_SK_EDGES = [(5, 6), (5, 7), (7, 9), (6, 8), (8, 10), (5, 11), (6, 12), (11, 12),
             (11, 13), (13, 15), (12, 14), (14, 16), (0, 5), (0, 6)]


def _write_skeleton_frame(results, shape):
    """PRIVACY_VIEW_V1: stick figures on a dark canvas, no room, no faces."""
    try:
        h, w = shape[:2]
        canvas = np.full((h, w, 3), 24, np.uint8)
        if len(results) > 0 and getattr(results[0], "keypoints", None) is not None:
            data = results[0].keypoints.data
            data = data.cpu().numpy() if hasattr(data, "cpu") else np.asarray(data)
            _gi = getattr(select_all_persons_tracked, "_ghost_idx", set())   # GHOST_FILTER_V1
            for _j, p in enumerate(data):
                if _j in _gi:
                    continue
                for a, b in _SK_EDGES:
                    if p[a][2] >= 0.3 and p[b][2] >= 0.3:
                        cv2.line(canvas, (int(p[a][0]), int(p[a][1])),
                                 (int(p[b][0]), int(p[b][1])), (120, 220, 90), 5, cv2.LINE_AA)
                if p[0][2] >= 0.3:
                    cv2.circle(canvas, (int(p[0][0]), int(p[0][1])), 18, (120, 220, 90), 4, cv2.LINE_AA)
                for x, y, c in p[5:]:
                    if c >= 0.3:
                        cv2.circle(canvas, (int(x), int(y)), 5, (255, 255, 255), -1, cv2.LINE_AA)
        cv2.imwrite("/dev/shm/.vigil_skel.tmp.jpg", canvas, [cv2.IMWRITE_JPEG_QUALITY, 70])
        os.replace("/dev/shm/.vigil_skel.tmp.jpg", "/dev/shm/vigil_skeleton.jpg")
    except Exception:
        pass


# FALL_REPLAY_V1: last 30 s of body points (no image), 5 per second.
_REPLAY = deque(maxlen=150)
_REPLAY_LAST = [0.0]


def _replay_push(kp, shape):
    try:
        now = time.time()
        if now - _REPLAY_LAST[0] < 0.2:
            return
        _REPLAY_LAST[0] = now
        h, w = float(shape[0]), float(shape[1])
        _REPLAY.append([round(now, 2),
                        [[round(float(p[0]) / w, 3), round(float(p[1]) / h, 3)] for p in kp],
                        [round(float(p[2]), 2) for p in kp]])
    except Exception:
        pass


_NAME_CACHE = [0.0, {}]


def _vigil_names():
    """NAME_OVERLAY_V1: id -> name for named people, refreshed every 10 s."""
    now = time.time()
    if now - _NAME_CACHE[0] > 10:
        _NAME_CACHE[0] = now
        try:
            import sqlite3 as _sq
            _c = _sq.connect(os.path.join(os.path.dirname(os.path.abspath(__file__)), "vigil.db"), timeout=2)
            _NAME_CACHE[1] = {r[0]: r[1] for r in _c.execute(
                "SELECT id, name FROM persons WHERE name IS NOT NULL AND name != ''")}
            _c.close()
        except Exception:
            pass
    return _NAME_CACHE[1]


def _vigil_labels(results):
    """[(xyxy, label, known, index)] for every box worth naming, using the
    same names as In view now. A body drawn twice is labelled once."""
    out = []
    if len(results) == 0:
        return out
    r = results[0]
    boxes = getattr(r, "boxes", None)
    if boxes is None or getattr(boxes, "xyxy", None) is None:
        return out
    xyxy = boxes.xyxy.cpu().numpy() if hasattr(boxes.xyxy, "cpu") else np.asarray(boxes.xyxy)
    ids = None
    if getattr(boxes, "id", None) is not None:
        _i = boxes.id.cpu().numpy() if hasattr(boxes.id, "cpu") else np.asarray(boxes.id)
        ids = [int(v) for v in _i]
    try:
        import person_hook as _ph
        t2p = dict(getattr(_ph, "_track_to_pid", {}) or {})
        st = dict(getattr(_ph, "_trk_status", {}) or {})
    except Exception:
        _ph = None
        t2p = {}
        st = {}
    names = _vigil_names()
    try:                                  # IDENTITY_V8: the same labels as In view now
        _fl = getattr(_ph, "_FRAME_LABELS", None) or {}
        fl = _fl.get("by_tid", {}) if time.time() - float(_fl.get("t", 0)) < 1.5 else {}
    except Exception:
        fl = {}
    for i, b in enumerate(xyxy):
        tid = ids[i] if ids is not None and i < len(ids) else None
        if tid is not None and tid in fl:
            pid, lab = fl[tid]
            if lab == "__dup__":
                continue                  # one body drawn twice: label it once
            name = names.get(pid) if pid else None
            label = name or (lab or "Identifying...") if pid is None else (name or "New person")
        else:
            pid = t2p.get(tid) if tid is not None else None
            name = names.get(pid) if pid else None
            label = name or ((st.get(tid) or "Identifying...") if pid is None else "New person")
        out.append((b, label, bool(name), i))
    return out


def _draw_tag(img, x1, y1, label, known, scale=0.9, thick=2):
    (tw, th), _ = cv2.getTextSize(label, cv2.FONT_HERSHEY_SIMPLEX, scale, thick)
    pad = int(9 * scale / 0.9)
    y0 = max(0, y1 - th - 2 * pad + 2)
    cv2.rectangle(img, (x1, y0), (x1 + tw + 2 * pad, y0 + th + pad + 5),
                  (75, 215, 50) if known else (70, 70, 70), -1)
    cv2.putText(img, label, (x1 + pad, y0 + th + pad - 3), cv2.FONT_HERSHEY_SIMPLEX, scale,
                (10, 20, 4) if known else (255, 255, 255), thick, cv2.LINE_AA)


def _vigil_annotate(results, frame):
    """Skeleton and box, labelled with the person's name instead of
    'id:7 person 0.87'."""
    try:
        if len(results) == 0:
            return frame
        img = results[0].plot(labels=False, conf=False)
        for b, label, known, _i in _vigil_labels(results):
            _draw_tag(img, int(b[0]), int(b[1]), label, known)
        return img
    except Exception:
        try:
            return results[0].plot()
        except Exception:
            return frame


# LIVE_SMOOTH_V1 ---------------------------------------------------------
# The live view is drawn from the camera's own frames (about 10 a second),
# not from the analysed frames, which arrive only a few times a second on a
# cloud CPU. The newest names, boxes and stick figures are drawn on top.
# Nothing is drawn unless someone is watching, so it costs nothing otherwise.
LIVE_W = 640
LIVE_FPS = 10.0
_LIVE = {"cap": None, "ov": None, "want_t": 0.0, "want_chk": 0.0}


def _live_wanted(view=None):
    """True while the app is watching (the server touches these files)."""
    now = time.time()
    names = ("video", "skeleton") if view is None else (view,)
    for v in names:
        try:
            if now - os.stat("/dev/shm/vigil_live_want_%s" % v).st_mtime < 5:
                return True
        except OSError:
            pass
    return False


def _live_update(results, shape):
    """Remember the newest boxes, names and joints for the live view."""
    now = time.time()
    if now - _LIVE["want_chk"] > 0.5:
        _LIVE["want_chk"] = now
        _LIVE["want_t"] = now if _live_wanted() else 0.0
    if not _LIVE["want_t"]:
        return
    items = []
    try:
        kd = None
        if len(results) > 0 and getattr(results[0], "keypoints", None) is not None:
            kd = results[0].keypoints.data
            kd = kd.cpu().numpy() if hasattr(kd, "cpu") else np.asarray(kd)
        gi = getattr(select_all_persons_tracked, "_ghost_idx", set())
        for b, label, known, i in _vigil_labels(results):
            if i in gi:
                continue
            k = kd[i].copy() if kd is not None and i < len(kd) else None
            items.append((np.asarray(b, dtype=np.float32).copy(), label, known, k))
    except Exception:
        items = []
    _LIVE["ov"] = {"t": now, "h": shape[0], "w": shape[1], "items": items}


def _live_render(src, ov, skeleton):
    h, w = src.shape[:2]
    sc = LIVE_W / float(w)
    H = max(1, int(round(h * sc)))
    if skeleton:
        img = np.full((H, LIVE_W, 3), 24, np.uint8)
    else:
        img = cv2.resize(src, (LIVE_W, H), interpolation=cv2.INTER_LINEAR)
    if ov and time.time() - ov["t"] < 1.5:
        for b, label, known, k in ov["items"]:
            x1, y1, x2, y2 = [int(v * sc) for v in b[:4]]
            col = (75, 215, 50) if known else (200, 200, 200)
            if not skeleton:
                cv2.rectangle(img, (x1, y1), (x2, y2), col, 2, cv2.LINE_AA)
            if k is not None:
                lw = 3 if skeleton else 2
                for a, c in _SK_EDGES:
                    if k[a][2] >= 0.3 and k[c][2] >= 0.3:
                        cv2.line(img, (int(k[a][0] * sc), int(k[a][1] * sc)),
                                 (int(k[c][0] * sc), int(k[c][1] * sc)), (120, 220, 90), lw, cv2.LINE_AA)
                if skeleton and k[0][2] >= 0.3:
                    cv2.circle(img, (int(k[0][0] * sc), int(k[0][1] * sc)), 10, (120, 220, 90), 3, cv2.LINE_AA)
            _draw_tag(img, x1, max(0, y1), label, known, scale=0.55, thick=1)
    return img


def _live_write(img, path):
    ok, buf = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, 62])
    if not ok:
        return
    tmp = path + ".tmp"
    with open(tmp, "wb") as f:
        f.write(buf.tobytes())
    os.replace(tmp, path)


def _live_loop():
    last_seq = -1
    period = 1.0 / LIVE_FPS
    while True:
        t0 = time.time()
        try:
            want_v = _live_wanted("video")
            want_s = _live_wanted("skeleton")
            cap = _LIVE.get("cap")
            if (want_v or want_s) and cap is not None:
                with cap._lock:
                    fr, seq = cap._frame, cap._seq
                    small = None
                    if fr is not None and seq != last_seq:
                        last_seq = seq
                        small = fr  # rendered below; the reader thread replaces, never edits, frames
                if small is not None:
                    ov = _LIVE.get("ov")
                    if want_v:
                        _live_write(_live_render(small, ov, False), "/dev/shm/vigil_live_video.jpg")
                    if want_s:
                        _live_write(_live_render(small, ov, True), "/dev/shm/vigil_live_skeleton.jpg")
        except Exception as e:
            _dbg_print("[LIVE] %s" % e)
        time.sleep(max(0.01, period - (time.time() - t0)) if _LIVE.get("cap") is not None else 0.5)


def _live_start():
    import threading
    if not _LIVE.get("thread"):
        _LIVE["thread"] = threading.Thread(target=_live_loop, daemon=True, name="vigil-live")
        _LIVE["thread"].start()


SEAT_REASON = "dropped onto the floor and stayed sitting"
# SEAT_SLIDE_V1: say what was seen, so the family knows it may be someone who sat down on purpose
# (no word "floor" here: the phone and e-mail alerts turn that word into "on the floor for over a minute")
SEAT_MESSAGE = "Someone went down quickly and is still sitting there"


def _fall_message(fd):
    return SEAT_MESSAGE if fd.reason == SEAT_REASON else "Fall detected by camera"


class FallDetector:
    """FALL_DETECTOR_V4 (v4.2) -- torso goes horizontal fast and stays down."""

    UP_ASPECT = 1.00            # compact: box taller than wide ...
    UP_TORSO_DEG = 40.0         # ... and torso near vertical (stand, kneel, squat)
    DOWN_TORSO_DEG = 55.0       # torso within 35 deg of horizontal
    DOWN_ASPECT_WITH_TORSO = 1.00
    DOWN_ASPECT_NO_TORSO = 1.80 # fallback when shoulders/hips are not visible
    MAX_DESCENT_S = 2.5         # measured: chair slumps 1.78 s and 2.07 s
    CANCEL_COMPACT_S = 1.0      # must look upright this long to cancel a fall
    MIN_PTS_COMPACT = 8         # 'upright' needs enough of the body visible
    HOLD_S = 3.0                # and stays down this long
    MIN_PTS = 5

    def __init__(self):
        self.state = "upright"
        self.last_up_t = 0.0
        self.down_since = None
        self.compact_since = None
        self.last_alert = 0.0
        self.hip_drop_pct = 0.0
        self.torso_angle = 0.0
        self.aspect = 0.0
        self._zones = self._load_zones()
        # FLOOR_V1: lying on the floor (outside the bed and couch zones) for a
        # long time alerts however the person got there: a slow slide, a fall
        # the detector missed, or someone who cannot get up.
        self.floor_since = None
        self.floor_last = 0.0
        self.floor_alerted = False
        # FALL_V5: body height and hip level over time, for falls the torso angle cannot see
        self.hist = deque(maxlen=90)          # (t, hip_y, top_y, bottom_y, box_h, compact)
        self.seat_since = None                # dropped fast onto the floor and stayed sitting
        self.seat_last = 0.0
        self.seat_alerted = False
        self.stood_h = None                   # SEAT_SLIDE_V1: how tall they were when last on their feet
        self.torsos = deque(maxlen=60)        # HEIGHT_KEPT_V1: upper body length, until they are seen standing
        self.seat_rise = deque(maxlen=60)     # HEIGHT_KEPT_V1: hips above the ankles while low down, share of height
        self.reason = ""
        # FALL_EPISODE_V1: where this person is, and how long they have clearly been on their feet
        self.cx = self.cy = None
        self.span = 0.0
        self.stand_since = None
        self.stand_last = 0.0
        # LAB_1224_V1
        self.born = 0.0                       # when this person started being followed without a break
        self.last_t = 0.0                     # last frame they were seen in
        self.first_t = 0.0                    # FALL_FOLLOW_V1: first frame of the tracker number this began with
        self.bed_y = None                     # BED_FALL_V1: how high in the picture they rest on the bed or couch
        self.bed_t = 0.0
        self.company = 0                      # FALL_FOLLOW_V1: how many people were in view in that frame
        self.down_now = False                 # clearly down, off the bed and couch, in that frame
        self.drop_now = False                 # NIGHT_LAB_V1: hips dropping fast in that frame, off the bed and couch
        self.at_side = False                  # ... and close to the left or right edge: may simply have walked out
        self.up_since = None                  # upright in any way (standing, sitting, kneeling) without a break since
        self.unseen = 0.0                     # time out of sight since last upright: not part of a slow descent
        self.soft = [0, 0]                    # since going down: frames in a held posture, all frames

    # LAB_1224_V1: a posture people hold on purpose (sitting up on the floor, squatting, hands and knees) is
    # given longer before it counts as a fall. Later, never silenced: it still alerts if it lasts.
    SOFT_HOLD_S = 20.0

    def _held_posture(self, kp, ang, aspect, H):
        """Body still upright (sitting on the floor, squatting, kneeling), or on hands and knees with the hips up."""
        if not H or ang is None:
            return False
        sh = (float(kp[5][1]) + float(kp[6][1])) / 2
        hip = (float(kp[11][1]) + float(kp[12][1])) / 2
        upright = ang < self.UP_TORSO_DEG and aspect < self.DOWN_ASPECT_NO_TORSO and hip - sh >= 0.10 * H
        if min(float(kp[13][2]), float(kp[14][2])) < 0.15:
            return upright
        return upright or (float(kp[13][1]) + float(kp[14][1])) / 2 - hip >= 0.20 * H      # hands and knees

    # FALL_V5 thresholds (fractions of the person's own standing height)
    V5 = os.environ.get("VIGIL_FALL_V5", "1") == "1"   # FALL_V5B: off on cloud cameras until validated
    SEAT_DROP = 0.17          # hips drop at least this far ...
    SEAT_RATE = 0.22          # ... at least this fast per second, over at most SEAT_WIN (falls ~0.3+, sitting down ~0.1-0.2)
    SEAT_WIN = 1.5
    SEAT_HOLD_S = 15.0        # and they stay sitting on the floor this long
    SEAT_LEVEL = 0.16         # hips within this of the ankles' level = sitting on the floor
    SEAT_CROUCH = 0.10        # HEIGHT_KEPT_V1: hips clearly above the ankles may be a crouch: SOFT_HOLD_S, not SEAT_HOLD_S
    HEIGHT_PER_TORSO = 2.75   # standing height / shoulder-to-hip length (lab recordings: middle half 2.75 to 3.5)
    FLAT_RATIO = 0.38         # lying seen end-on: shorter than this share of standing height
    FLAT_HIP = 0.17           # with the hips this close to the lowest point

    def _standing_h(self, now):
        hs = [h for (t, _hy, _ty, _by, h, c) in self.hist if c and now - t <= 20.0]
        return max(hs) if len(hs) >= 2 else None

    @staticmethod
    def _hip_y(kp):
        ys = [float(kp[i][1]) for i in (11, 12) if float(kp[i][2]) >= 0.3]
        return sum(ys) / len(ys) if ys else None

    @staticmethod
    def _ankle_y(kp):
        ys = [float(kp[i][1]) for i in (15, 16) if float(kp[i][2]) >= 0.25]
        return sum(ys) / len(ys) if ys else None

    @staticmethod
    def _load_zones():
        try:
            import json
            path = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                "fall_zones.json")
            with open(path) as f:
                data = json.load(f)
            zones = [(float(z["x1"]), float(z["y1"]),
                      float(z["x2"]), float(z["y2"])) for z in data]
            print("[ZONES] %d furniture zone(s) loaded" % len(zones))
            return zones
        except Exception:
            return []

    def _in_zone(self, pts, frame_shape):
        # ZONES_HOT_RELOAD_V1: pick up zones saved from the app within 5 s.
        try:
            _now = time.time()
            if _now - getattr(self, "_zchk", 0.0) > 5:
                self._zchk = _now
                _p = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fall_zones.json")
                _m = os.path.getmtime(_p) if os.path.exists(_p) else 0
                if _m != getattr(self, "_zmtime", None):
                    if getattr(self, "_zmtime", None) is not None:
                        self._zones = self._load_zones()
                    self._zmtime = _m
        except Exception:
            pass
        if not self._zones or frame_shape is None:
            return False
        try:
            fh, fw = float(frame_shape[0]), float(frame_shape[1])
            cx = float(pts[:, 0].mean()) / fw
            cy = float(pts[:, 1].mean()) / fh
            for (x1, y1, x2, y2) in self._zones:
                if x1 <= cx <= x2 and y1 <= cy <= y2:
                    return True
        except Exception:
            pass
        return False

    @staticmethod
    def _torso_deg(kp):
        """Angle of the shoulder-to-hip line from vertical. 0 = upright,
        90 = lying flat. None when shoulders or hips are not visible."""
        try:
            ls, rs, lh, rh = kp[KP_LS], kp[KP_RS], kp[KP_LH], kp[KP_RH]
            if min(float(ls[2]), float(rs[2]), float(lh[2]), float(rh[2])) < 0.3:
                return None
            dx = (float(ls[0]) + float(rs[0])) / 2 - (float(lh[0]) + float(rh[0])) / 2
            dy = (float(ls[1]) + float(rs[1])) / 2 - (float(lh[1]) + float(rh[1])) / 2
            return float(np.degrees(np.arctan2(abs(dx), abs(dy) + 1e-6)))
        except Exception:
            return None

    @staticmethod
    def _legs_standing(kp, frame_shape):
        """FALL_V43: thigh hanging below the hip and shin continuing down =
        the person is on their feet (bending over), not lying on the floor."""
        try:
            fh = float(frame_shape[0]) if frame_shape is not None else None
            def pt(i, c=0.25):
                return (float(kp[i][0]), float(kp[i][1])) if float(kp[i][2]) >= c else None
            ls, rs, lh, rh = pt(5), pt(6), pt(11), pt(12)
            sh = [p for p in (ls, rs) if p]
            hp = [p for p in (lh, rh) if p]
            if not sh or not hp:
                return False
            sx, sy = sum(p[0] for p in sh) / len(sh), sum(p[1] for p in sh) / len(sh)
            hx, hy = sum(p[0] for p in hp) / len(hp), sum(p[1] for p in hp) / len(hp)
            torso = ((sx - hx) ** 2 + (sy - hy) ** 2) ** 0.5
            if torso < 10:
                return False
            for k_i, a_i, h_p in ((13, 15, lh), (14, 16, rh)):
                k = pt(k_i)
                hpt = h_p or (hx, hy)
                if k is None:
                    continue
                dy, dx = k[1] - hpt[1], abs(k[0] - hpt[0])
                if dy < 0.5 * torso or dx > dy:          # thigh not hanging down
                    continue
                a_any = (float(kp[a_i][0]), float(kp[a_i][1])) if float(kp[a_i][2]) >= 0.1 else None
                if fh and a_any and a_any[1] >= 0.98 * fh:
                    return True                          # shin runs off the bottom
                a = pt(a_i)
                if a and (a[1] - k[1]) >= 0.4 * torso and abs(a[0] - k[0]) <= (a[1] - k[1]):
                    return True                          # shin hangs below the knee
            return False
        except Exception:
            return False

    def update(self, kp, frame_shape=None, now=None):
        now = time.time() if now is None else now      # FALL_LAB_V1: replays pass their own clock
        try:
            pts = kp[kp[:, 2] >= CONF_THRESHOLD]
        except Exception:
            return False
        if len(pts) < self.MIN_PTS:
            return False
        w = float(pts[:, 0].max() - pts[:, 0].min())
        h = float(pts[:, 1].max() - pts[:, 1].min())
        if h < 10.0:
            return False
        aspect = w / h
        ang = self._torso_deg(kp)
        if ang is not None and frame_shape is not None:
            try:
                _fh, _fw = float(frame_shape[0]), float(frame_shape[1])
                for _i in (5, 6, 11, 12):
                    _x, _y = float(kp[_i][0]), float(kp[_i][1])
                    if _x <= 0.01 * _fw or _x >= 0.99 * _fw or _y <= 0.01 * _fh or _y >= 0.99 * _fh:
                        ang = None          # FALL_V43: clamped at the edge, not a real position
                        break
            except Exception:
                pass
        self.aspect = aspect
        if ang is not None:
            self.torso_angle = ang
        self.hip_drop_pct = float(min(1.0, aspect / 2.0))
        self.cx = float(pts[:, 0].max() + pts[:, 0].min()) / 2.0
        self.cy = float(pts[:, 1].max() + pts[:, 1].min()) / 2.0
        self.span = max(w, h)

        compact = (len(pts) >= self.MIN_PTS_COMPACT and aspect < self.UP_ASPECT
                   and (ang is None or ang < self.UP_TORSO_DEG))
        if ang is not None:
            down = ang >= self.DOWN_TORSO_DEG and aspect >= self.DOWN_ASPECT_WITH_TORSO
        else:
            down = aspect >= self.DOWN_ASPECT_NO_TORSO
        legs_up = self._legs_standing(kp, frame_shape)
        _Hr = self._standing_h(now)
        _sw = abs(float(kp[5][0]) - float(kp[6][0])) if min(float(kp[5][2]), float(kp[6][2])) >= 0.3 else 0.0
        if legs_up and _Hr and h < 0.42 * _Hr and _sw >= 0.33 * h:
            legs_up = False          # FALL_V5: tiny "standing" legs are a body lying end-on, not legs
        # FALL_EPISODE_V1: upright torso over legs that hang down = standing. Sitting, however
        # upright, does not count, so only really getting up ends a fall episode.
        # LAB_1224_V1: leaning over a table is standing too: the hips are high above the feet.
        _hy, _ay = self._hip_y(kp), self._ankle_y(kp)
        leaning = bool(legs_up and _Hr and _hy is not None and _ay is not None and _ay - _hy >= 0.40 * _Hr)
        if (compact and legs_up) or leaning:
            if self.stand_since is None:
                self.stand_since = now
            self.stand_last = now
        elif self.stand_since is not None and now - self.stand_last > 1.0:
            self.stand_since = None
        if down and legs_up:
            down = False            # FALL_V43: bending over, still on their feet
            self.last_up_t, self.unseen = now, 0.0    # a fall is timed from the last moment on their feet
        # SEAT_SLIDE_V1: remember how tall they are when on their feet. The history holds only seconds of
        # pictures, so someone sliding off a chair, or 8 s after going down, had no standing height left.
        # Nobody crosses the room without being on their feet, so it stays right for where they are.
        if compact and legs_up:
            self.stood_h = h if self.stood_h is None else max(h, self.stood_h + 0.1 * (h - self.stood_h))
        # FALL_V5: what the torso angle cannot see
        top, bot = float(pts[:, 1].min()), float(pts[:, 1].max())
        hip_y = self._hip_y(kp)
        H_ref = self._standing_h(now)
        # HEIGHT_KEPT_V1: never seen on their feet yet (in a chair when VIGIL started): judged from their upper body
        if self.stood_h is None and ang is not None and ang < 20.0 and aspect < self.UP_ASPECT:
            self.torsos.append((float(kp[11][1]) + float(kp[12][1]) - float(kp[5][1]) - float(kp[6][1])) / 2.0)
        _guess = self.HEIGHT_PER_TORSO * float(np.median(self.torsos)) if len(self.torsos) >= 10 else 0.0
        H_seat = max(H_ref or 0.0, self.stood_h or _guess) or None   # SEAT_SLIDE_V1: for sitting on the floor only
        flat = False
        seated_floor = False
        if H_ref and hip_y is not None and not legs_up:
            # lying along the camera's line of sight: short, and the hips are at the bottom
            flat = h < self.FLAT_RATIO * H_ref and (bot - hip_y) < self.FLAT_HIP * H_ref
            # FALL_V5B: distance-proof. Someone far from the camera is small but still narrow;
            # a body lying end-on is wide for its height (shoulders span >= a third of it).
            try:
                sw = abs(float(kp[5][0]) - float(kp[6][0])) if min(float(kp[5][2]), float(kp[6][2])) >= 0.3 else 0.0
            except Exception:
                sw = 0.0
            flat = flat and sw >= 0.33 * h
        if H_seat and hip_y is not None and not legs_up:
            ank = self._ankle_y(kp)
            seated_floor = ank is not None and abs(ank - hip_y) < self.SEAT_LEVEL * H_seat and h < 0.62 * H_seat
        if flat:
            compact = False                      # short and "upright"-angled, but lying end-on
        self.hist.append((now, hip_y, top, bot, h, bool(compact)))
        if not self.V5:
            flat = seated_floor = False
        if flat and not down:
            down = True
            self.reason = "lying, seen end-on"
        elif down:
            self.reason = "lying"
        in_zone = self._in_zone(pts, frame_shape)
        if self.last_t and 1.0 < now - self.last_t <= FALL_LOST_KEEP_S:
            self.unseen += now - self.last_t
        if not compact:
            self.up_since = None
        elif self.up_since is None or now - self.last_t > 2.0:
            self.up_since = now
        self.last_t, self.down_now = now, bool(down and not in_zone)
        self.drop_now = bool(not in_zone and not legs_up and self._fast_drop(now, H_ref))
        try:
            self.at_side = not 0.06 <= self.cx / float(frame_shape[1]) <= 0.94
        except Exception:
            self.at_side = False
        if self.state == "falling":
            self.soft[0] += self._held_posture(kp, ang, aspect, H_seat)      # HEIGHT_KEPT_V1: not forgotten after 8 s
            self.soft[1] += 1
        if seated_floor and not in_zone:
            if self.seat_since is None and self._fast_drop(now, H_seat):
                self.seat_since = now
                self.seat_rise.clear()
            if self.seat_since is not None:
                self.seat_last = now
                self.seat_rise.append((self._ankle_y(kp) - hip_y) / H_seat)
        elif self.seat_since is not None and now - self.seat_last > 3.0:
            self.seat_since = None
            self.seat_alerted = False
        if (self.seat_since is not None and not self.seat_alerted and now - self.seat_since >= (
                self.SOFT_HOLD_S if np.median(self.seat_rise) > self.SEAT_CROUCH else self.SEAT_HOLD_S)
                and now - self.last_alert > FALL_COOLDOWN_SEC):
            self.seat_alerted = True
            self.last_alert = now
            self.reason = SEAT_REASON
            return True
        if down and not in_zone:
            if self.floor_since is None:
                self.floor_since = now
            self.floor_last = now
        elif compact or in_zone or now - self.floor_last > 4.0:
            self.floor_since = None          # brief lost points do not restart the clock
            self.floor_alerted = False

        if compact and H_seat and h >= 0.8 * H_seat:
            self.seat_since = None               # back on their feet
            self.seat_alerted = False
        if compact:
            self.last_up_t, self.unseen = now, 0.0
            if self.state == "falling":
                # One upright-looking frame while down is usually lost body
                # points, not recovery. Cancel only if it holds for a second.
                if self.compact_since is None:
                    self.compact_since = now
                if now - self.compact_since < self.CANCEL_COMPACT_S:
                    return False
            if self.state != "upright":
                self.state = "upright"
                self.down_since = None
            self.compact_since = None
            return False
        self.compact_since = None

        if self.state == "upright":
            if down:
                dt = now - self.last_up_t - self.unseen
                if in_zone:
                    self.state = "resting"
                elif dt <= self.MAX_DESCENT_S:
                    self.state = "falling"
                    self.down_since = now
                    self.soft = [0, 0]
                else:
                    self.state = "resting"      # lay down on purpose
                _dbg_print("[FALL_DBG] down a=%.2f torso=%s descent=%.2fs zone=%s -> %s" % (
                    aspect, ("%.0f" % ang) if ang is not None else "NA",
                    dt, in_zone, self.state))
            return False

        # BED_FALL_V1: resting on the bed, then lying clearly lower and off it: they fell out. This used to wait for
        # the 60 s on-the-floor rule, because only someone who had been upright could "fall".
        if self.state == "resting":
            if in_zone:
                self.bed_y = self.cy if self.bed_y is None or now - self.bed_t > 5.0 else 0.8 * self.bed_y + 0.2 * self.cy
                self.bed_t = now
            elif (down and self.bed_y is not None and now - self.bed_t <= 5.0
                    and self.cy - self.bed_y >= max(0.2 * self.span, 0.05 * float(frame_shape[0]) if frame_shape is not None else 0.0)):
                self.state, self.down_since, self.soft, self.bed_y = "falling", now, [0, 0], None
                self.reason = "fell off the bed or couch"
                return False

        if self.state == "falling":
            # Furniture is judged at the moment of going down. A fall that
            # starts on the floor and ends against the couch is still a fall.
            if now - self.down_since >= self.HOLD_S:
                if in_zone and not down:
                    self.state = "resting"     # FALL_V43: ended up sitting on the bed/couch
                    _dbg_print("[FALL_DBG] ended seated in a furniture zone -> resting")
                    return False
                if now - self.down_since < self.hold_needed():
                    return False
                self.state = "fallen"
                if now - self.last_alert > FALL_COOLDOWN_SEC:
                    self.last_alert = now
                    return True
        return False


    def hold_needed(self):
        """Seconds down before an alert: longer while most of that time was a held posture."""
        return self.SOFT_HOLD_S if self.soft[0] * 2 > self.soft[1] else self.HOLD_S

    def _fast_drop(self, now, H_ref):
        """FALL_V5: the hips fell at least SEAT_DROP of standing height, at least SEAT_RATE per second."""
        if not H_ref:
            return False
        pts = [(t, hy) for (t, hy, _a, _b, _h, _c) in self.hist if hy is not None and now - t <= 4.0]
        if len(pts) >= 2:          # the drop must happen within SEAT_WIN seconds
            pts = [p for p in pts if pts[-1][0] - p[0] <= self.SEAT_WIN + 0.01] or pts[-2:]
        if len(pts) < 2:
            return False
        t_end, y_end = pts[-1]
        for t, y in pts[:-1]:
            dy = (y_end - y) / H_ref
            dt = max(t_end - t, 1e-3)
            if dy >= self.SEAT_DROP and dy / dt >= self.SEAT_RATE:
                return True
        return False

    def standing_for(self, now=None):
        """FALL_EPISODE_V1: seconds this person has clearly been on their feet (0 if not)."""
        if self.stand_since is None:
            return 0.0
        return (time.time() if now is None else now) - self.stand_since

    def floor_alert_due(self, after_s, now=None):
        """FLOOR_V1: True once per stay on the floor, after `after_s` seconds."""
        if after_s <= 0 or self.floor_since is None or self.floor_alerted:
            return False
        if (time.time() if now is None else now) - self.floor_since >= after_s:
            self.floor_alerted = True
            return True
        return False


FLOOR_ALERT_S = float(os.environ.get("VIGIL_FLOOR_ALERT_S", "60"))   # 0 turns it off


class CameraMoveWatch:
    """CAM_MOVED_V1/V3 -- notices when the camera has been moved or turned, so the
    bed and couch areas (drawn on the old view) are redrawn.

    Every 30 s the scene is compared with the reference view saved when the areas
    were drawn, AND with views of the same room remembered in other light
    (scene_refs/: morning sun, afternoon shade, evening lamps). Fixed things in the
    room are matched. The camera counts as moved only when the room is clearly
    there but shifted or turned against every remembered view, 4 checks in a row.
    CAM_MOVED_V3: sunlight moving across a room changes which features can be
    found, which used to read as "the room is gone" after 5 minutes and asked
    every few hours. Now:
      - contrast is evened out before matching (sun and shade look alike),
      - a confident "same view" in new light is remembered automatically, and so
        is the view whenever someone answers "it did not move",
      - "fixed features not found" alone needs 2 hours in a row, not 5 minutes.
    Day/night (colour vs infrared), darkness and people in view are never judged.
    """
    CHECK_S = 30.0
    NEEDED = 4            # clear shift or turn: 2 minutes in a row
    NEEDED_LOST = 240     # room not recognisable at all: 2 hours in a row (CAM_MOVED_V3)
    BANK_MAX = 12         # remembered views in other light
    SAME = dict(shift=0.012, rot=1.0, scale=0.03, inliers=40)

    def __init__(self):
        self.base = os.path.dirname(os.path.abspath(__file__))
        self.ref_path = os.path.join(self.base, "scene_reference.jpg")
        self.flag_path = os.path.join(self.base, "camera_moved.json")
        self.zones_path = os.path.join(self.base, "fall_zones.json")
        self.bank_dir = None
        self.started = time.time()
        self.last = 0.0
        self.strikes = 0
        self.lost_strikes = 0
        self.refs = {}       # path -> (mtime, gray, colour, bright, kp, des)
        self.main_m = None
        self.orb = cv2.ORB_create(nfeatures=1000)
        self.bf = cv2.BFMatcher(cv2.NORM_HAMMING)
        self.clahe = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8))

    def _bank(self):
        return self.bank_dir or os.path.join(self.base, "scene_refs")

    def _prep(self, frame):
        h, w = frame.shape[:2]
        sc = 480.0 / max(w, 1)
        small = cv2.resize(frame, (480, max(1, int(h * sc))))
        b, g, r = [c.astype(np.int16) for c in cv2.split(small)]
        colour = float((np.abs(r - g) + np.abs(b - g)).mean())
        gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)
        bright = float(gray.mean())
        return self.clahe.apply(gray), colour, bright

    def _zones_exist(self):
        try:
            with open(self.zones_path) as f:
                return len(json.load(f)) > 0
        except Exception:
            return False

    def save_reference(self, frame):
        try:
            cv2.imwrite(self.ref_path + ".tmp.jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, 85])
            os.replace(self.ref_path + ".tmp.jpg", self.ref_path)
            print("[CAM_MOVED] reference view saved", flush=True)
        except Exception as e:
            print("[CAM_MOVED] could not save reference: %s" % e, flush=True)

    def _load_refs(self):
        """Main reference plus the bank, re-read only when files change."""
        paths = [self.ref_path]
        bank = self._bank()
        try:
            m = os.path.getmtime(self.ref_path)
        except OSError:
            return []
        if self.main_m is not None and m != self.main_m:
            self.refs = {}                               # a new main view: everything else is old
        self.main_m = m
        if os.path.isdir(bank):
            paths += sorted(os.path.join(bank, f) for f in os.listdir(bank) if f.endswith(".jpg"))
        out = []
        for p in paths:
            try:
                pm = os.path.getmtime(p)
            except OSError:
                continue
            r = self.refs.get(p)
            if not r or r[0] != pm:
                img = cv2.imread(p)
                if img is None:
                    continue
                gray, colour, bright = self._prep(img)
                kp, des = self.orb.detectAndCompute(gray, None)
                r = self.refs[p] = (pm, gray, colour, bright, kp, des)
            out.append((p,) + r)
        for p in list(self.refs):
            if p not in paths:
                self.refs.pop(p, None)
        return out

    def _remember(self, frame, bright):
        """Keep this view as the same room in this light (oldest learned views go first)."""
        try:
            bank = self._bank()
            os.makedirs(bank, exist_ok=True)
            p = os.path.join(bank, "light_%03d_%d.jpg" % (int(bright), int(time.time())))
            cv2.imwrite(p + ".tmp.jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, 85])
            os.replace(p + ".tmp.jpg", p)
            learned = sorted(f for f in os.listdir(bank) if f.startswith("light_"))
            while len(learned) > self.BANK_MAX:
                old = min(learned, key=lambda f: int(f.rsplit("_", 1)[1].split(".")[0]))
                os.remove(os.path.join(bank, old))
                learned.remove(old)
            print("[CAM_MOVED] same view in new light (brightness %d): remembered" % bright, flush=True)
        except Exception as e:
            print("[CAM_MOVED] could not remember view: %s" % e, flush=True)

    def _compare(self, kp, des, rkp, rdes, width):
        """'same' (confident), 'moved' (room found, but shifted or turned), or 'lost'."""
        if des is None or rdes is None or len(kp) < 40 or len(rkp) < 40:
            return "skip", ""
        pairs = self.bf.knnMatch(rdes, des, k=2)
        good = [a for a, b in (p for p in pairs if len(p) == 2) if a.distance < 0.75 * b.distance]
        if len(good) < 15:
            return "lost", "the room's fixed features are not in view (%d matches)" % len(good)
        src = np.float32([rkp[g.queryIdx].pt for g in good])
        dst = np.float32([kp[g.trainIdx].pt for g in good])
        M, inl = cv2.estimateAffinePartial2D(src, dst, method=cv2.RANSAC, ransacReprojThreshold=4.0)
        if M is None or inl is None or int(inl.sum()) < 12:
            return "lost", "no consistent match with the saved view"
        n = int(inl.sum())
        shift = float(np.hypot(M[0, 2], M[1, 2])) / width
        rot = abs(float(np.degrees(np.arctan2(M[1, 0], M[0, 0]))))
        scale = float(np.hypot(M[0, 0], M[1, 0]))
        if shift > 0.04 or rot > 3.0 or abs(scale - 1.0) > 0.08:
            return "moved", "view shifted %.0f%%, turned %.0f degrees" % (shift * 100, rot)
        S = self.SAME
        if n >= S["inliers"] and shift < S["shift"] and rot < S["rot"] and abs(scale - 1.0) < S["scale"]:
            return "same", ""
        return "near", ""                                # roughly the same view; not confident enough to learn

    def update(self, frame, person_present):
        now = time.time()
        if now - self.last < self.CHECK_S or frame is None:
            return
        self.last = now
        try:
            # CAM_MOVED_V4: a raised question is re-checked, not frozen. If the view matches the room
            # again (the "move" was only light, or the flag was left by older code), it is withdrawn
            # by itself, so the app stops asking about a camera that never moved.
            flagged = os.path.exists(self.flag_path)
            if not os.path.exists(self.ref_path):
                if self._zones_exist() and now - self.started > 60 and not person_present:
                    self.save_reference(frame)
                return
            refs = self._load_refs()
            if not refs or person_present:
                return                                   # CAM_MOVED_V2: people hide and add features
            gray, colour, bright = self._prep(frame)
            if bright < 35:
                return                                   # too dark to judge
            kp, des = self.orb.detectAndCompute(gray, None)
            results, comparable = [], False
            for _p, _m, rgray, rcolour, rbright, rkp, rdes in refs:
                if rbright < 35 or (colour < 4.0) != (rcolour < 4.0):
                    continue                             # infrared vs colour: not comparable
                near_light = abs(bright - rbright) <= 0.25 * rbright
                comparable = comparable or near_light
                verdict, why = self._compare(kp, des, rkp, rdes, gray.shape[1])
                results.append((verdict, why, near_light))
                if verdict in ("same", "near"):
                    break
            verdicts = [r[0] for r in results]
            if "same" in verdicts or "near" in verdicts:
                self.strikes = self.lost_strikes = 0
                if flagged:
                    try:
                        os.remove(self.flag_path)
                        print("[CAM_MOVED] the view matches the room again: question withdrawn", flush=True)
                    except OSError:
                        pass
                seen_light = any(abs(bright - r[4]) <= 0.12 * max(r[4], 1) and (colour < 4.0) == (r[3] < 4.0)
                                 for r in refs)
                if "same" in verdicts and not seen_light:
                    self._remember(frame, bright)        # the same room in light not seen before
                return
            moved = [r for r in results if r[0] == "moved" and r[2]]
            lost = [r for r in results if r[0] == "lost"]   # any light: 2 hours unrecognised in every light is a move
            if moved:
                self.strikes += 1
                why = moved[0][1]
                print("[CAM_MOVED] check %d/%d: %s" % (self.strikes, self.NEEDED, why), flush=True)
            else:
                self.strikes = 0
            if lost and not moved and len(lost) == len(results):
                self.lost_strikes += 1
                if self.lost_strikes % 20 == 1:
                    print("[CAM_MOVED] room not recognised (%d/%d checks): %s"
                          % (self.lost_strikes, self.NEEDED_LOST, lost[0][1]), flush=True)
            elif not lost:
                self.lost_strikes = 0
            if flagged:
                return                                   # already asked; keep checking, do not re-ask
            if self.strikes >= self.NEEDED or self.lost_strikes >= self.NEEDED_LOST:
                why = moved[0][1] if moved else lost[0][1]
                with open(self.flag_path, "w") as f:
                    json.dump({"moved": True, "at": datetime.now().isoformat(timespec="seconds"), "reason": why}, f)
                print("[CAM_MOVED] camera has moved: asking for the bed and couch areas to be redrawn", flush=True)
        except Exception as e:
            print("[CAM_MOVED] check error: %s" % e, flush=True)


_CAM_MOVE = [None]


# FALL_V44: one fall detector and one replay per tracked person.
_FALL_BY_TID = {}
_REPLAY_BY_TID = {}
_TID_SEEN = {}
_FALL_LAST_ALERT = [0.0]
_FALL_SOLO = [None, 0.0]   # FALL_V45
_PROBE_CHK = [0.0]


_PROBE_SHAPE = [None]


def _replay_push_tid(tid, kp, shape):
    try:
        now = time.time()
        _PROBE_SHAPE[0] = [int(shape[0]), int(shape[1])]
        q = _REPLAY_BY_TID.setdefault(tid, deque(maxlen=200))
        if q and now - q[-1][0] < 0.2:
            return
        h, w = float(shape[0]), float(shape[1])
        q.append([round(now, 2),
                  [[round(float(p[0]) / w, 3), round(float(p[1]) / h, 3)] for p in kp],
                  [round(float(p[2]), 2) for p in kp]])
    except Exception:
        pass


# FALL_EPISODE_V1 ------------------------------------------------------------
# One fall, one alert. On Nov 16 a person sitting on the floor set off an alert every
# minute for over an hour: each small movement, and each new tracker ID, restarted a
# detector that then alerted again. Now an alert opens an episode at that spot, and
# nothing more is sent from that spot until someone has stood up there (on their feet
# for FALL_REARM_STAND_S), or FALL_REARM_MAX_S has passed. A fall somewhere else in the
# room still alerts at once. Reminders for an alert nobody acknowledged are the
# server's job (after 5 minutes, then every 15), not the detector's.
FALL_EPISODE = os.environ.get("VIGIL_FALL_EPISODE", "1") == "1"      # "0" restores the old behaviour
FALL_REARM_STAND_S = 4.0
FALL_REARM_ALONE_S = 10.0
FALL_REARM_MAX_S = float(os.environ.get("VIGIL_FALL_REARM_S", "1800"))
_FALL_EPISODES = []          # [{"t", "cx", "cy", "r"}]
_FALL_SUPPRESSED = [0, 0.0]  # how many were held back, and when that was last logged


def _fall_episodes_tick(now, detectors, alone=None):
    """Every frame: an episode ends when someone stands up at that spot, or after FALL_REARM_MAX_S.
    LAB_1224_V1: also when the only person in view is on their feet anywhere in the room (alone): they are
    not on the floor. An old alert at the bed used to hold back a real fall there minutes later. Someone
    who came into view after the alert may be a helper, so they must be alone on their feet for longer."""
    if not _FALL_EPISODES:
        return
    live = []
    for ep in _FALL_EPISODES:
        if now - ep["t"] >= FALL_REARM_MAX_S:
            continue
        got_up = any(d is not None and d.cx is not None and d.standing_for(now) >= FALL_REARM_STAND_S
                     and (d.stand_since or 0) > ep["t"]
                     and abs(d.cx - ep["cx"]) <= ep["r"] for d in detectors)
        if alone is not None and (alone.stand_since or 0) > ep["t"]:
            got_up = got_up or alone.standing_for(now) >= (
                FALL_REARM_STAND_S if alone.born <= ep["t"] else FALL_REARM_ALONE_S)
        # NIGHT_LAB_V1: or sitting or kneeling upright somewhere else. Someone who moved to a chair across the
        # room is not on the floor at the old spot; two slides off that chair were held back.
        if alone is not None and alone.up_since is not None and alone.up_since > ep["t"] and alone.cx is not None \
                and abs(alone.cx - ep["cx"]) > ep["r"]:
            got_up = got_up or now - alone.up_since >= (
                FALL_REARM_STAND_S if alone.born <= ep["t"] else FALL_REARM_ALONE_S)
        if got_up:
            print("[FALL] someone is back on their feet where the last alert was: ready to alert again", flush=True)
        else:
            live.append(ep)
    _FALL_EPISODES[:] = live


def _fall_episode_blocks(fd, now, shape=None):
    """True if this detector's alert belongs to a fall that has already been reported."""
    if not FALL_EPISODE or fd is None or fd.cx is None:
        return False
    try:
        fw = float(shape[1]) if shape is not None else 0.0
    except Exception:
        fw = 0.0
    for ep in _FALL_EPISODES:
        if abs(fd.cx - ep["cx"]) <= max(ep["r"], 0.12 * fw) and abs(fd.cy - ep["cy"]) <= 1.5 * max(ep["r"], 0.12 * fw):
            _FALL_SUPPRESSED[0] += 1
            if now - _FALL_SUPPRESSED[1] > 60:
                _FALL_SUPPRESSED[1] = now
                print("[FALL] same spot as the alert %.0f s ago and nobody has stood up there: not alerting again "
                      "(%d held back so far)" % (now - ep["t"], _FALL_SUPPRESSED[0]), flush=True)
            return True
    return False


def _fall_episode_open(fd, now):
    if fd is None or fd.cx is None:
        return
    _FALL_EPISODES.append({"t": now, "cx": fd.cx, "cy": fd.cy, "r": max(60.0, 0.75 * fd.span)})
    del _FALL_EPISODES[:-6]


def _fall_to_send(fd, kp, shape, now):
    """One frame for one person: True if there is a fall to report now.
    HELD_BACK_V1: a repeat that is held back was never sent, so it must not start this person's 30 s pause.
    It used to: a slide at the old spot was held back, and a real fall seconds after getting up stayed silent."""
    if not fd.update(kp, shape):
        return False
    if now - _FALL_LAST_ALERT[0] > FALL_COOLDOWN_SEC and not _fall_episode_blocks(fd, now, shape):
        return True
    fd.last_alert = 0.0
    return False


# FALL_FOLLOW_V1: the tracker often gives a falling person a new number, because their shape changes so fast. With
# one person in view the solo detector carried on regardless; with two, the new number started from nothing and the
# fall was missed. (Public clips with a second person beside them: 31 of 68 falls before.) Now a new number that
# appears where someone was lost a moment ago IS that person.
FOLLOW_S = 5.0               # how long someone lost is waited for; someone going down for FALL_LOST_KEEP_S
FOLLOW_YOUNG_S = 3.0         # a new number may be recognised this long after it appeared
FOLLOW_OVERLAP_S = 1.5       # the old and the new number are often both there for a moment
FOLLOW_NEAR = 0.8            # of the body's length


def _kp_place(kp):
    pts = kp[kp[:, 2] >= CONF_THRESHOLD]
    if len(pts) < 4:
        return None
    x1, x2, y1, y2 = (float(v) for v in (pts[:, 0].min(), pts[:, 0].max(), pts[:, 1].min(), pts[:, 1].max()))
    return (x1 + x2) / 2.0, (y1 + y2) / 2.0, max(x2 - x1, y2 - y1)


def _near(fd, place, reach=FOLLOW_NEAR):
    return (fd is not None and fd.cx is not None and place is not None and
            float(np.hypot(fd.cx - place[0], fd.cy - place[1])) <= reach * max(fd.span, 0.6 * place[2]))


def _going_down(fd):
    return fd.state in ("falling", "fallen") or fd.down_now or fd.drop_now


def _was_going_down_here(kp, now):
    """Someone was seen going down at this spot a moment ago, so an unsure shape here is most likely them."""
    place = _kp_place(kp)
    return any(d is not None and _going_down(d) and now - d.last_t <= FALL_LOST_KEEP_S and _near(d, place)
               for d in [_FALL_SOLO[0]] + list(_FALL_BY_TID.values()))


def _fall_follow(persons, tids, now):
    """The number to use for each person: their tracker number, after moving the memory of someone just lost here
    to a new number, or the lost person's number for a shape the tracker gave none."""
    out = [tids[i] if tids and i < len(tids) else None for i in range(len(persons))]
    here = set(t for t in out if t is not None)
    for i, kp in enumerate(persons):
        fd = _FALL_BY_TID.get(out[i]) if out[i] is not None else None
        if fd is not None and now - fd.first_t > FOLLOW_YOUNG_S:
            continue
        place, best = _kp_place(kp), None
        for k, o in _FALL_BY_TID.items():
            if k in here or o is fd or o.cx is None or not o.last_t or (fd is not None and (
                    o.first_t >= fd.first_t or fd.first_t < o.last_t - FOLLOW_OVERLAP_S)):
                continue
            if now - o.last_t > (FALL_LOST_KEEP_S if _going_down(o) else FOLLOW_S) or not _near(o, place):
                continue
            d = float(np.hypot(o.cx - place[0], o.cy - place[1]))
            if best is None or d < best[0]:
                best = (d, k)
        if best is None:
            continue
        k = best[1]
        if out[i] is None:
            out[i] = k
        else:
            _FALL_BY_TID[out[i]] = _FALL_BY_TID.pop(k)
            if k in _REPLAY_BY_TID:
                _REPLAY_BY_TID[out[i]] = _REPLAY_BY_TID.pop(k)
            _TID_SEEN.pop(k, None)
        here.add(out[i])
    return out


def _fall_per_person(persons, tids, shape, client):
    """Run a fall detector for every tracked person. Returns True if an alert was sent."""
    now = time.time()
    sent = False
    tids = _fall_follow(persons, tids, now)          # FALL_FOLLOW_V1
    # FALL_V45: with one real person in view, one detector follows them even
    # when the tracker changes their id mid-fall.
    try:
        _nr = int(getattr(select_all_persons_tracked, "_n_real", len(persons)))
    except Exception:
        _nr = len(persons)
    _one = 0
    if _nr == 0 and persons and _FALL_SOLO[0] is not None and now - _FALL_SOLO[1] <= FALL_LOST_KEEP_S:
        # FALL_FOLLOW_V1: with only faint shapes in view, follow the one where the person was. Clothes on a hook
        # used to take over for a moment, looked upright, and the fall was forgotten.
        _one = next((i for i, k in enumerate(persons) if _near(_FALL_SOLO[0], _kp_place(k), 1.2)), None)
    if persons and _one is not None and (_nr == 1 or (_nr == 0 and (len(persons) == 1 or _FALL_SOLO[0] is not None))):   # FALL_V46
        # LAB_1224_V1: someone last seen going down is remembered for longer than someone who walked out.
        # NIGHT_LAB_V1: so is anyone lost in the middle of the picture: found again lying on the floor, they
        # fell while the camera could not see them. Only someone lost at the side may have left the room.
        _keep = FALL_LOST_KEEP_S if _FALL_SOLO[0] is not None and (
            _FALL_SOLO[0].state == "falling" or not _FALL_SOLO[0].at_side) else 5.0
        if _FALL_SOLO[0] is None or now - _FALL_SOLO[1] > _keep:
            # FALL_FOLLOW_V1: someone who was one of two people a moment ago keeps what is known about them
            _kn = _FALL_BY_TID.get(tids[_one]) if tids[_one] is not None else None
            _FALL_SOLO[0] = copy.deepcopy(_kn) if _kn is not None and now - _kn.last_t <= FOLLOW_S else FallDetector()
            _FALL_SOLO[0].born = now
        _FALL_SOLO[1] = now
        if _fall_to_send(_FALL_SOLO[0], persons[_one], shape, now):
            _FALL_LAST_ALERT[0] = now
            _fd = _FALL_SOLO[0]
            _fall_episode_open(_fd, now)
            print(f"[FALL] track=solo hip={_fd.hip_drop_pct:.2f} torso={_fd.torso_angle:.0f} aspect={_fd.aspect:.2f}",
                  flush=True)
            client.alert_fall(_fd.hip_drop_pct, _fd.torso_angle, message=_fall_message(_fd))
            try:
                _t0 = tids[_one] if (tids and tids[_one] is not None) else "main"
                _frames = [f for f in list(_REPLAY_BY_TID.get(_t0, [])) if f[0] >= now - 30]
                client._post("/alert/fall/replay", {"frames": _frames})
            except Exception:
                pass
            sent = True
        elif _FALL_SOLO[0].floor_alert_due(FLOOR_ALERT_S) and now - _FALL_LAST_ALERT[0] > FALL_COOLDOWN_SEC \
                and not _fall_episode_blocks(_FALL_SOLO[0], now, shape):
            _FALL_LAST_ALERT[0] = now
            _fd = _FALL_SOLO[0]
            _fall_episode_open(_fd, now)
            print("[FALL] track=solo on the floor for %.0f s" % (now - (_fd.floor_since or now)), flush=True)
            client.alert_fall(_fd.hip_drop_pct, _fd.torso_angle,
                              message="Person on the floor for over %d seconds" % FLOOR_ALERT_S)
            sent = True
    elif _nr >= 2:
        _FALL_SOLO[0] = None   # FALL_V46: only two clear people restart it
    _fall_episodes_tick(now, [_FALL_SOLO[0]] + list(_FALL_BY_TID.values()),
                        _FALL_SOLO[0] if persons and _nr <= 1 else None)
    for i, kp in enumerate(persons):
        tid = tids[i] if (tids and i < len(tids) and tids[i] is not None) else ("main" if i == 0 else None)
        if tid is None:
            continue
        _TID_SEEN[tid] = now
        _replay_push_tid(tid, kp, shape)
        fd = _FALL_BY_TID.get(tid)
        if fd is None:
            fd = _FALL_BY_TID[tid] = FallDetector()
            fd.first_t = now
        fd.company = _nr
        if _fall_to_send(fd, kp, shape, now):
            _FALL_LAST_ALERT[0] = now
            _fall_episode_open(fd, now)
            print(f"[FALL] track={tid} hip={fd.hip_drop_pct:.2f} torso={fd.torso_angle:.0f} aspect={fd.aspect:.2f}", flush=True)
            client.alert_fall(fd.hip_drop_pct, fd.torso_angle, message=_fall_message(fd))
            try:
                frames = [f for f in list(_REPLAY_BY_TID.get(tid, [])) if f[0] >= now - 30]
                client._post("/alert/fall/replay", {"frames": frames})
            except Exception:
                pass
            sent = True
    for t in [t for t, s in _TID_SEEN.items() if now - s > 60]:
        _TID_SEEN.pop(t, None)
        _FALL_BY_TID.pop(t, None)
        _REPLAY_BY_TID.pop(t, None)
    return sent


# LAB_1224_V1: a fall that ends out of sight (behind furniture, or below the edge of the picture).
FALL_LOST_S = 6.0
FALL_LOST_KEEP_S = 30.0


def _fall_lost_tick(now, shape, client):
    """Every frame, also with nobody in view: the one person here was last seen going down, and has not been
    seen since. Returns True if an alert was sent."""
    fd = _FALL_SOLO[0]
    if _FALL_BY_TID and any(d.company >= 2 for d in _FALL_BY_TID.values()):
        # FALL_FOLLOW_V1: two people were in view and the one going down was lost while the other is still there
        _nr = int(getattr(select_all_persons_tracked, "_n_real", 0))
        for d in list(_FALL_BY_TID.values()):
            if d.company < 2 or _nr >= d.company or d.state != "falling" or not d.down_now or d.at_side:
                continue
            if not max(FALL_LOST_S, d.hold_needed()) <= now - d.last_t <= FALL_LOST_KEEP_S:
                continue
            d.state = "fallen"                           # once per fall
            if now - _FALL_LAST_ALERT[0] <= FALL_COOLDOWN_SEC or _fall_episode_blocks(d, now, shape):
                continue
            return _fall_lost_send(d, now, now - d.last_t, client)
    if fd is None or fd.state == "fallen" or not (fd.state == "falling" and fd.down_now or fd.drop_now):
        return False
    # FALL_FOLLOW_V1: only real people count as "still seen"; clothes on a hook used to hold this alert back
    gone = now - max([_FALL_SOLO[1]] + [t for i, t in _TID_SEEN.items()
                                        if i not in _FALL_BY_TID or _FALL_BY_TID[i].company >= 1])
    if gone < max(FALL_LOST_S, fd.hold_needed() if fd.soft[1] else 0.0) or gone > FALL_LOST_KEEP_S:
        return False
    fd.state = "fallen"                                  # once per fall
    if now - _FALL_LAST_ALERT[0] <= FALL_COOLDOWN_SEC or _fall_episode_blocks(fd, now, shape):
        return False
    return _fall_lost_send(fd, now, gone, client)


def _fall_lost_send(fd, now, gone, client):
    _FALL_LAST_ALERT[0] = now
    _fall_episode_open(fd, now)
    print("[FALL] track=solo went down and has been out of view for %.0f s" % gone, flush=True)
    client.alert_fall(fd.hip_drop_pct, fd.torso_angle, message="Someone went down and is now out of the camera's view")
    return True


def _probe_check():
    """FALL_PROBE: save the last 40 s of everyone's body points on request."""
    now = time.time()
    if now - _PROBE_CHK[0] < 1.0:
        return
    _PROBE_CHK[0] = now
    flag = "/dev/shm/vigil_probe"
    if not os.path.exists(flag):
        return
    try:
        import json as _js
        label = (open(flag).read().strip() or "probe")[:60]
        os.remove(flag)
        d = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fall_probes")
        os.makedirs(d, exist_ok=True)
        try:
            with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "fall_zones.json")) as _zf:
                _zones = _js.load(_zf)
        except Exception:
            _zones = []
        out = {"label": label, "t": now, "shape": _PROBE_SHAPE[0], "zones": _zones, "tracks": {
            str(t): [f for f in list(q) if f[0] >= now - 40] for t, q in _REPLAY_BY_TID.items()}}
        with open(os.path.join(d, label + ".json"), "w") as f:
            _js.dump(out, f)
        print("[PROBE] saved %s (%d tracks)" % (label, len(out["tracks"])), flush=True)
    except Exception as e:
        print("[PROBE] error: %s" % e, flush=True)


class ActivityTracker:
    def __init__(self, client):
        self.client = client
        self.state = "absent"
        self.state_start = time.time()
        self.candidate_state = None
        self.candidate_start = None
        self.last_present = 0
        self.stillness_alerted = False
        self._hip_hist = deque(maxlen=15)

    def _movement(self, kp):
        def get(idx):
            if kp[idx, 2] >= CONF_THRESHOLD: return np.array([kp[idx,0], kp[idx,1]])
            return None
        lh=get(KP_LH); rh=get(KP_RH)
        if lh is None or rh is None: return 0.0
        hip = (lh+rh)/2
        self._hip_hist.append(hip)
        if len(self._hip_hist) < 2: return 0.0
        deltas = [np.linalg.norm(self._hip_hist[i]-self._hip_hist[i-1]) for i in range(1, len(self._hip_hist))]
        return float(np.mean(deltas))

    def update(self, person_present, kp=None, body_scale_px=1.0):
        now = time.time()
        if person_present: self.last_present = now
        if person_present and kp is not None:
            mag = self._movement(kp)/max(body_scale_px, 1.0)
            desired = "active" if mag > 0.012 else "still"
        elif now-self.last_present > ABSENT_TIMEOUT_SEC:
            desired = "absent"
        else:
            desired = self.state
        if desired != self.state:
            if self.candidate_state != desired:
                self.candidate_state = desired; self.candidate_start = now
            elif now-self.candidate_start >= STATE_DEBOUNCE_SEC:
                self._transition(desired, now)
        else:
            self.candidate_state = None
        if self.state == "still":
            elapsed = now-self.state_start
            in_hours = ACTIVE_HOURS_START <= datetime.now().hour < ACTIVE_HOURS_END
            if elapsed >= STILLNESS_ALERT_MIN*60 and in_hours and not self.stillness_alerted:
                self.stillness_alerted = True
                self.client.alert_stillness(elapsed)
                print(f"[ALERT] Stillness {elapsed/60:.0f} min")

    def _transition(self, new_state, now):
        duration = now-self.state_start
        started_iso = datetime.fromtimestamp(self.state_start).isoformat()
        ended_iso = datetime.fromtimestamp(now).isoformat()
        self.client.activity_event(self.state, started_iso, ended_iso, duration)
        print(f"[ACTIVITY] {self.state} -> {new_state} ({duration/60:.1f} min)")
        self.state = new_state
        self.state_start = now
        self.candidate_state = None
        self.stillness_alerted = False

def compute_posture(kp):
    def get(idx):
        if kp[idx, 2] >= CONF_THRESHOLD: return np.array([kp[idx,0], kp[idx,1]])
        return None
    ls=get(KP_LS); rs=get(KP_RS); lh=get(KP_LH); rh=get(KP_RH); nose=get(KP_NOSE)
    if not (ls is not None and rs is not None and lh is not None and rh is not None): return {}
    smid=(ls+rs)/2; hmid=(lh+rh)/2
    # POSTURE_VIEW_V1: shoulder level and head position only mean something when the
    # person faces the camera. Side-on (walking across the room) the shoulders overlap
    # and the score fell to 0 for a perfectly upright person, so skip those views.
    if abs(ls[0]-rs[0]) < 0.45*float(np.linalg.norm(smid-hmid)): return {}
    sasym=float(abs(ls[1]-rs[1])/(abs(ls[0]-rs[0])+1e-6)*100); sasym=min(sasym,50.0)
    dx=smid[0]-hmid[0]; dy=smid[1]-hmid[1]
    trunk=float(np.degrees(np.arctan2(abs(dx),abs(dy)+1e-6)))
    hf=0.0
    if nose is not None:
        bw=abs(ls[0]-rs[0])+1e-6
        hf=float(abs(nose[0]-smid[0])/bw*100); hf=min(hf,50.0)
    score=float(max(0,100-trunk*1.5-sasym*0.8-hf*0.5))
    return {"posture_score":round(score,1),"trunk_lean_deg":round(trunk,1),"shoulder_asymmetry_pct":round(sasym,1),"head_forward_deg":round(hf,1)}

def select_all_persons(result, conf_threshold=0.4):
    """Returns list of all detected person keypoints with sufficient confidence."""
    if result.keypoints is None or len(result.keypoints.data) == 0:
        return []
    persons = []
    boxes = result.boxes
    for i, kp_data in enumerate(result.keypoints.data):
        kp = kp_data.cpu().numpy()
        valid_pts = np.sum(kp[:, 2] >= conf_threshold)
        if valid_pts >= 6:
            if boxes is not None and i < len(boxes.xyxy):
                b = boxes.xyxy[i]
                area = (b[2]-b[0]).item() * (b[3]-b[1]).item()
            else:
                area = 0
            persons.append((kp, area))
    # Sort by area descending (largest = closest person = resident)
    persons.sort(key=lambda x: x[1], reverse=True)
    return [p[0] for p in persons]

_GHOST_SEEN = {}   # GHOST_FILTER_V1: track id -> [first x, first y, has moved]


def _is_ghost(conf, tid, kp, width):
    """GHOST_FILTER_V1: a faint detection that has never moved is not a person."""
    try:
        if conf >= ID_MIN_CONF:
            return False
        if tid is None:
            return True
        pts = kp[kp[:, 2] >= 0.3]
        if len(pts) == 0:
            return True
        cx, cy = float(pts[:, 0].mean()), float(pts[:, 1].mean())
        st = _GHOST_SEEN.get(tid)
        if st is None:
            if len(_GHOST_SEEN) > 500:
                _GHOST_SEEN.clear()
            _GHOST_SEEN[tid] = [cx, cy, False]
            return True
        if not st[2] and abs(cx - st[0]) + abs(cy - st[1]) > 0.03 * max(1.0, float(width)):
            st[2] = True
        return not st[2]
    except Exception:
        return False


def select_all_persons_tracked(result, conf_threshold=0.4):
    """Like select_all_persons, but preserves ByteTrack IDs.

    Returns a list of (keypoints, track_id) sorted largest-area first.
    track_id is None when tracking data is unavailable for a detection.
    """
    if result.keypoints is None or len(result.keypoints.data) == 0:
        return []
    boxes = result.boxes
    ids = None
    if boxes is not None and getattr(boxes, "id", None) is not None:
        try:
            ids = boxes.id.cpu().numpy().astype(int)
        except Exception:
            ids = None
    out = []
    _ghost_idx = set()   # GHOST_FILTER_V1
    select_all_persons_tracked._ghost_idx = _ghost_idx
    select_all_persons_tracked._n_real = 0
    for i, kp_data in enumerate(result.keypoints.data):
        kp = kp_data.cpu().numpy()
        _unsure = False
        if np.sum(kp[:, 2] >= conf_threshold) < 6:
            continue
        # Drop low-confidence phantom boxes (furniture, reflections, shadows).
        # Observed 0.20 / 0.11 detections were spawning identities.
        if boxes is not None and getattr(boxes, "conf", None) is not None and i < len(boxes.conf):
            if float(boxes.conf[i]) < 0.5:
                # FALL_FOLLOW_V1: people lying down are harder to recognise. Where someone was just seen going
                # down, a less sure shape still counts for the fall rules; it is never given a name (_is_ghost).
                if float(boxes.conf[i]) < 0.2 or not _was_going_down_here(kp, time.time()):
                    continue
                _unsure = True
        if boxes is not None and i < len(boxes.xyxy):
            b = boxes.xyxy[i]
            area = (b[2]-b[0]).item() * (b[3]-b[1]).item()
        else:
            area = 0
        tid = int(ids[i]) if (ids is not None and i < len(ids)) else None
        # TRACK_DBG: real confidences + ids, throttled. Remove once validated.
        try:
            import time as _tt
            _now = _tt.time()
            if _now - getattr(select_all_persons_tracked, "_last_dbg", 0) > 5:
                select_all_persons_tracked._last_dbg = _now
                _confs = boxes.conf.cpu().numpy().round(2).tolist() if boxes is not None else []
                _dbg_print("[TRACK_DBG] dets=%d confs=%s ids=%s" % (
                    len(_confs), _confs,
                    ids.tolist() if ids is not None else None))
        except Exception:
            pass
        # GHOST_FILTER_V1: keep the box confidence and whether this is a ghost.
        _c = 1.0
        try:
            if boxes is not None and getattr(boxes, "conf", None) is not None and i < len(boxes.conf):
                _c = float(boxes.conf[i])
        except Exception:
            pass
        try:
            _w = result.orig_shape[1]
        except Exception:
            _w = 1920
        _g = _is_ghost(_c, tid, kp, _w) or _unsure
        if _g:
            _ghost_idx.add(i)
        out.append((kp, area, tid, _g))
    # Real people first (largest first), ghosts last.
    out.sort(key=lambda x: (not x[3], x[1]), reverse=True)
    select_all_persons_tracked._n_real = sum(1 for p in out if not p[3])
    select_all_persons_tracked._ghost_idx = _ghost_idx
    return [(p[0], p[2]) for p in out]


def select_main_person(result, conf_threshold=0.4):
    """Returns keypoints of the largest (closest) person — the resident."""
    persons = select_all_persons(result, conf_threshold)
    return persons[0] if persons else None

_VIGIL_DEBUG = os.environ.get("VIGIL_DEBUG", "0") == "1"


def _dbg_print(*args, **kwargs):
    """Diagnostic output, suppressed unless VIGIL_DEBUG=1."""
    if _VIGIL_DEBUG:
        print(*args, **kwargs)


class ThreadedCapture:
    """Drop-in replacement for cv2.VideoCapture, built for RTSP.

    A background thread reads continuously and keeps only the newest frame,
    so the main loop never blocks on decoding and never processes a stale
    frame. This replaces the old eight-grab flush, which measured 211 ms
    per iteration (74% of the loop) and held the pipeline near 3.5 fps.
    """

    def __init__(self, src):
        import threading
        self._cap = cv2.VideoCapture(src)
        try:
            self._cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
        except Exception:
            pass
        self._lock = threading.Lock()
        self._frame = None
        self._ok = False
        self._seq = 0
        self._last_seq = -1
        self.last_new = __import__("time").time()   # STALL_WATCHDOG_V1: when the camera last sent a new frame
        self._running = True
        self._t = threading.Thread(target=self._loop, daemon=True)
        self._t.start()
        # wait up to 5 s for the first frame so startup does not look like
        # a dead stream and trigger an immediate reconnect
        import time as _tm
        end = _tm.time() + 5.0
        while _tm.time() < end:
            with self._lock:
                if self._frame is not None:
                    break
            _tm.sleep(0.02)

    def _loop(self):
        import time as _tm
        while self._running:
            try:
                ok, fr = self._cap.read()
            except Exception:
                ok, fr = False, None
            if not ok or fr is None:
                with self._lock:
                    self._ok = False
                _tm.sleep(0.05)
                continue
            with self._lock:
                self._frame = fr
                self._ok = True
                self._seq += 1
                self.last_new = _tm.time()

    def isOpened(self):
        try:
            return self._cap.isOpened()
        except Exception:
            return False

    def set(self, *a):
        try:
            return self._cap.set(*a)
        except Exception:
            return False

    def get(self, *a):
        try:
            return self._cap.get(*a)
        except Exception:
            return 0

    def grab(self):
        return True   # the reader thread always holds the newest frame

    def retrieve(self, *a, timeout=0.3):
        import time as _tm
        end = _tm.time() + timeout
        while True:
            with self._lock:
                fr, ok, seq = self._frame, self._ok, self._seq
                if fr is not None and seq != self._last_seq:
                    self._last_seq = seq
                    return ok, fr.copy()
            if _tm.time() >= end:
                if fr is None:
                    return False, None
                return ok, fr.copy()
            _tm.sleep(0.004)

    def read(self):
        return self.retrieve()

    def release(self):
        self._running = False
        try:
            self._t.join(timeout=1.0)
        except Exception:
            pass
        try:
            self._cap.release()
        except Exception:
            pass


# STALL_WATCHDOG_V1: after a power cut the camera pipeline once ran for 40 minutes, then sat for
# 10 hours without a crash: no new frames, no heartbeats, the service still "running", so systemd
# never restarted it and the app showed the camera offline. A hang inside the camera reader or
# the main loop cannot be undone from inside, so if either stops moving the process exits and
# systemd starts it fresh (Restart=always, set by jetson_doctor.sh --install).
_BEAT = {"t": 0.0}
STALL_LOOP_S = float(os.environ.get("VIGIL_STALL_LOOP_S", "120"))      # main loop stuck
STALL_FRAMES_S = float(os.environ.get("VIGIL_STALL_FRAMES_S", "90"))   # camera sends nothing new


def _stall_reason(now, beat, last_new, is_stream):
    if beat and now - beat > STALL_LOOP_S:
        return "the pipeline has not moved for %.0f s" % (now - beat)
    if is_stream and last_new and now - last_new > STALL_FRAMES_S:
        return "no new picture from the camera for %.0f s" % (now - last_new)
    return None


def _no_login(src):
    """LOG_LOGIN_V1: a camera address without its user name and password, for the log."""
    import re
    return re.sub(r"//[^/]*@", "//", str(src))


STUCK_TRACE_S = 15.0


def _trace_if_stuck(now, beat, traced):
    """STUCK_TRACE_V1: once per freeze, write down where every thread is. On 2026-12-24 the program froze when
    the first person came into view, and the restart after 2 minutes threw the unwritten log lines away."""
    if not beat or now - beat < STUCK_TRACE_S or traced == beat:
        return traced
    import faulthandler
    print("[STUCK] no new frame handled for %.0f s; this is where it is:" % (now - beat), flush=True)
    try:
        faulthandler.dump_traceback(file=sys.stdout, all_threads=True)
    except Exception as e:
        print("[STUCK] could not write it down: %s" % e, flush=True)
    return beat


def _start_stall_watchdog(src):
    import threading
    is_stream = isinstance(src, str) and src.lower().startswith(("rtsp", "http"))

    def _watch():
        traced = 0.0
        while True:
            time.sleep(5)
            traced = _trace_if_stuck(time.time(), _BEAT["t"], traced)
            cap = _LIVE.get("cap")
            why = _stall_reason(time.time(), _BEAT["t"], getattr(cap, "last_new", 0), is_stream)
            if why:
                print("[STALL] %s: restarting the camera pipeline" % why, flush=True)
                os._exit(3)
    threading.Thread(target=_watch, daemon=True, name="stall-watchdog").start()


# POSE_SAFE_V1: another pose model is only ever an extra. If it does not load, does not give 17 body points, or the
# program keeps restarting with it, the camera goes back to the model it always had, by itself. Watching comes first.
SAFE_MODEL = "yolov8n-pose.pt"
MODEL_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "pose_model.txt")   # written by tools/switch_model.py
MODEL_STARTS = 4                 # this many starts ...
MODEL_STARTS_S = 900.0           # ... within 15 minutes: that model is not used


def _chosen_model(path=None):
    """The model to use: VIGIL_POSE_MODEL, else the one tools/switch_model.py chose, else the usual one."""
    if os.environ.get("VIGIL_POSE_MODEL"):
        return os.environ["VIGIL_POSE_MODEL"]
    try:
        with open(path or MODEL_FILE) as f:
            return f.read().strip() or SAFE_MODEL
    except OSError:
        return SAFE_MODEL


def _too_many_starts(now=None, path=None):
    """Notes this start; True if the program has been starting over and over."""
    path, now = path or MODEL_FILE + ".starts", time.time() if now is None else now
    try:
        with open(path) as f:
            old = [float(x) for x in f.read().split()]
    except (OSError, ValueError):
        old = []
    old = [t for t in old if -1 <= now - t < MODEL_STARTS_S] + [now]
    try:
        with open(path, "w") as f:
            f.write(" ".join("%.3f" % t for t in old[-20:]))   # START_TIMES_V1: rounded up, a start lay in the future and was not counted
    except OSError:
        pass
    return len(old) >= MODEL_STARTS


def _load_pose_model(name, load=None):
    """The pose model, tried on an empty picture first. Never leaves the camera without one."""
    load = load or (lambda n: YOLO(n, task="pose"))
    if name != SAFE_MODEL:
        try:
            if _too_many_starts():
                raise RuntimeError("the camera program restarted %d times in 15 minutes with it" % MODEL_STARTS)
            if name.endswith(".engine") and not os.path.exists(name):
                raise RuntimeError("the file is missing")
            model = load(name)
            r = model.predict(np.zeros((720, 1280, 3), np.uint8), verbose=False)[0]
            if r.keypoints is None or tuple(r.keypoints.data.shape[1:]) != (17, 3):
                raise RuntimeError("it does not give 17 body points")
            return model
        except Exception as e:
            print("[POSE] %s cannot be used (%s). Using %s" % (os.path.basename(name), str(e)[:200], SAFE_MODEL), flush=True)
    return load(SAFE_MODEL)


_PF = {"n": 0, "loop": 0.0, "inf": 0.0, "plot": 0.0, "prev": None, "t_inf": 0.0, "t_plot": 0.0}


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--source",default=os.environ.get("VIGIL_RTSP_URL"),
                        help="Camera source (RTSP URL or device index). Falls back to VIGIL_RTSP_URL env var so credentials don't have to be passed on the command line.")
    parser.add_argument("--server",default=DEFAULT_SERVER)
    parser.add_argument("--model",default=_chosen_model())
    parser.add_argument("--debug",action="store_true")
    parser.add_argument("--room-id", default="room_1",
                        help="Room identifier for multi-camera setups")
    args=parser.parse_args()
    if not args.source:
        print("[FATAL] No --source given and VIGIL_RTSP_URL not set"); sys.exit(1)

    print(f"[INIT] Loading model: {args.model}")
    model=_load_pose_model(args.model)
    src=int(args.source) if args.source.isdigit() else args.source
    print(f"[INIT] Opening source: {_no_login(src)}")
    cap=ThreadedCapture(src)
    _LIVE["cap"] = cap; _live_start()   # LIVE_SMOOTH_V1
    cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
    if not cap.isOpened():
        print(f"[FATAL] Cannot open: {_no_login(src)}"); sys.exit(1)

    client=ServerClient(args.server)
    client.room_id = args.room_id
    gait=GaitTracker(TARGET_FPS)
    fall=FallDetector()
    bedexit = BedExitDetector(fall)
    activity=ActivityTracker(client)
    calib=Calibrator()
    tracker = PersonTracker() if PERSON_TRACKING else None
    last_tracker_report = 0
    last_sync_stride_count = 0
    frame_idx=0; last_hb=0; last_sync=0; last_snapshot=0; last_fps_t=time.time(); fps_frames=0; cur_fps=TARGET_FPS

    print("[INIT] VIGIL camera pipeline running. Ctrl+C to stop.")
    _start_stall_watchdog(src)
    try:
        while True:
            _BEAT["t"] = time.time()
            person_present = False  # reset every frame
            # PERF_DBG: per-stage timing. Remove once frame rate is fixed.
            _pf_now = time.time()
            if _PF["prev"] is not None:
                _PF["loop"] += _pf_now - _PF["prev"]
                _PF["n"] += 1
            _PF["prev"] = _pf_now
            if _PF["n"] >= 40:
                _n = float(_PF["n"])
                _lp = _PF["loop"] / _n * 1000
                _in = _PF["inf"] / _n * 1000
                _pl = _PF["plot"] / _n * 1000
                _dbg_print("[PERF_DBG] fps=%.1f loop_ms=%.0f infer_ms=%.0f plot_ms=%.0f other_ms=%.0f"
                      % (1000.0 / _lp if _lp > 0 else 0, _lp, _in, _pl, _lp - _in - _pl))
                _PF.update(n=0, loop=0.0, inf=0.0, plot=0.0)
            # Flush stale RTSP buffer frames — keeps feed within 1-2s of live
            for _flush in range(8): cap.grab()
            ok, frame = cap.retrieve()
            if not ok:
                print("[WARN] Frame read failed — retrying"); time.sleep(2)
                cap.release(); cap=ThreadedCapture(src); _LIVE["cap"] = cap; cap.set(cv2.CAP_PROP_BUFFERSIZE, 1); continue

            try:
                frame_idx+=1; fps_frames+=1; now=time.time()
                if now-last_fps_t>=5:
                    cur_fps=fps_frames/(now-last_fps_t); globals()['cur_fps_dbg']=cur_fps; fps_frames=0; last_fps_t=now

                _PF["t_inf"] = time.time()
                results=model.track(frame,persist=True,tracker="vigil_bytetrack.yaml",verbose=False)
                _PF["inf"] += time.time() - _PF["t_inf"]
                person_present = False
                kp = None
                person_count = 0
                main_pid = None
                if len(results) > 0:
                    _tracked = select_all_persons_tracked(results[0], CONF_THRESHOLD)
                    all_persons = [t[0] for t in _tracked]
                    _track_ids = [t[1] for t in _tracked]
                    # GHOST_FILTER_V1: only real people go to identity.
                    _nq = getattr(select_all_persons_tracked, "_n_real", len(all_persons))
                    main_pid = vigil_track_persons(all_persons[:_nq], frame=frame,
                                                   track_ids=_track_ids[:_nq])
                    if all_persons:
                        globals().setdefault('_PIDS_WIN', set()).add(main_pid)
                    person_count = len(all_persons)
                    if person_count > 0:
                        kp = all_persons[0]  # Track the largest person (resident)
                        person_present = True
                        if person_count > 1:
                            print(f"[MULTI] {person_count} people detected — tracking resident (largest)")

                    # Multi-person tracking
                    if tracker and len(all_persons) > 0:
                        cadences = [gait.cadence_spm if i == 0 else None for i in range(len(all_persons))]
                        assignments = tracker.update(all_persons, cadences)

                        # Report new confident persons to server every 60 seconds
                        now_t = time.time()
                        if now_t - last_tracker_report >= 60:
                            to_report = tracker.get_persons_to_report()
                            if to_report:
                                last_tracker_report = now_t
                                persons_data = [tracker.get_signature_summary(pid) for pid in to_report]
                                client._post("/persons/detect", {
                                    "room_id": client.room_id,
                                    "persons": persons_data,
                                })
                                tracker.mark_reported(to_report)
                                if len(to_report) > 1 or tracker.get_active_count() > 1:
                                    print(f"[MULTI-PERSON] {tracker.get_active_count()} people detected in frame")

                # Write latest annotated frame to shared memory for MJPEG streaming
                _PF["t_plot"] = time.time()
                _PF["sk"] = _PF.get("sk", 0) + 1
                try:
                    # Encode the live-stream frame every 2nd iteration. The
                    # MJPEG view stays smooth and ~20 ms per frame is recovered.
                    _live_update(results, frame.shape)   # LIVE_SMOOTH_V1
                    try:                                 # CAMERA_SPOT_V1: only while the app's setup screen is open
                        import camera_spot
                        camera_spot.tick(frame, results)
                    except Exception as _se:
                        print("[SPOT] %s" % _se, flush=True)
                    if _PF["sk"] % 2 == 0 and not _LIVE["want_t"]:   # LIVE_VIDEO_V1; the live view covers it while watched
                        annotated_frame = _vigil_annotate(results, frame)
                        cv2.imwrite('/dev/shm/vigil_latest.jpg', annotated_frame,
                                    [cv2.IMWRITE_JPEG_QUALITY, 70])
                        _write_skeleton_frame(results, frame.shape)
                    # Clean frame for the face service. The annotated frame
                    # above has skeleton dots over the eyes and nose, which
                    # would corrupt facial landmark measurement.
                    if _PF["sk"] % 3 == 0:
                        # Atomic write: a reader must never see a partial
                        # JPEG. os.replace is atomic on the same filesystem.
                        cv2.imwrite('/dev/shm/.vigil_raw.tmp.jpg', frame,
                                    [cv2.IMWRITE_JPEG_QUALITY, 80])
                        os.replace('/dev/shm/.vigil_raw.tmp.jpg',
                                   '/dev/shm/vigil_raw.jpg')
                except Exception:
                    pass
                _PF["plot"] += time.time() - _PF["t_plot"]

                client.refresh_config()
                fh=frame.shape[0]
                try:                                     # CAM_MOVED_V1
                    if _CAM_MOVE[0] is None:
                        _CAM_MOVE[0] = CameraMoveWatch()
                    _CAM_MOVE[0].update(frame, person_present)
                except Exception:
                    pass

                _fall_lost_tick(time.time(), frame.shape, client)
                if person_present and kp is not None:
                    n_ok=kp[KP_NOSE,2]>=CONF_THRESHOLD
                    a_ok=kp[KP_LA,2]>=CONF_THRESHOLD or kp[KP_RA,2]>=CONF_THRESHOLD
                    if n_ok and a_ok:
                        ay=kp[KP_LA,1] if kp[KP_LA,2]>=CONF_THRESHOLD else kp[KP_RA,1]
                        calib.update(kp[KP_NOSE,1],ay,True)
                    bedexit.update(kp, frame.shape, client)
                    _replay_push(kp, frame.shape)
                    # FALL_V44: every tracked person has their own detector.
                    _fall_per_person(locals().get('all_persons') or [kp],
                                     locals().get('_track_ids') or [None], frame.shape, client)
                    _probe_check()
                    gait.update(kp,frame_idx,fh)
                    # Head crop for the face service. MediaPipe downscales
                    # its input, so a face that is ~60 px in a 1920x1080
                    # frame is a few pixels by the time the detector sees
                    # it. Cropping the head and upscaling fixes that.
                    if _PF.get("sk", 0) % 3 == 0:
                        try:
                            _hk = kp[0:5]
                            _hv = _hk[_hk[:, 2] >= 0.3]
                            if len(_hv) >= 2:
                                _cx = float(_hv[:, 0].mean())
                                _cy = float(_hv[:, 1].mean())
                                _sh = kp[5:7]
                                _sv = _sh[_sh[:, 2] >= 0.3]
                                if len(_sv) == 2:
                                    _box = max(abs(float(_sv[0][0]) - float(_sv[1][0])), 50.0)
                                else:
                                    _box = max(float(_hv[:, 0].max() - _hv[:, 0].min()) * 3.0, 50.0)
                                _fh0, _fw0 = frame.shape[:2]
                                _x1 = max(0, int(_cx - _box))
                                _x2 = min(_fw0, int(_cx + _box))
                                _y1 = max(0, int(_cy - _box * 1.2))
                                _y2 = min(_fh0, int(_cy + _box * 0.9))
                                if (_x2 - _x1) > 30 and (_y2 - _y1) > 30:
                                    _crop = cv2.resize(frame[_y1:_y2, _x1:_x2], (256, 256),
                                                       interpolation=cv2.INTER_CUBIC)
                                    cv2.imwrite('/dev/shm/.vigil_face.tmp.jpg', _crop,
                                                [cv2.IMWRITE_JPEG_QUALITY, 92])
                                    os.replace('/dev/shm/.vigil_face.tmp.jpg',
                                               '/dev/shm/vigil_face.jpg')
                        except Exception:
                            pass
                    bscale=max(np.percentile(list(calib.max_body_px),90) if calib.max_body_px else 100,1)
                    _rp0 = getattr(client, 'resident_pid', None)
                    if _rp0 and main_pid and main_pid != _rp0:
                        activity.update(False)        # someone else is the main person
                    else:
                        activity.update(True,kp,bscale)
                else:
                    activity.update(False)

                if now-last_sync>=CAMERA_SYNC_SEC:
                    last_sync=now
                    # cadence_spm and gait_speed_ms are both derived from the same
                    # underlying stride timing, so they must share one freshness gate.
                    # gait_speed_ms previously had no gate at all: once cadence data
                    # went stale (e.g. the tracked person stopped walking or left
                    # frame) it kept computing from the last-known strides forever,
                    # silently repeating a stale reading into the DB every sync cycle.
                    # WALK_GATE_V1: walking numbers only from a real walk in this window
                    # (at least 4 new foot strikes). Shifting on a chair or standing
                    # used to repeat the last cadence and speed every 20 s.
                    _walked = (gait._stride_count - last_sync_stride_count) >= 4
                    cadence_fresh = _walked and gait.cadence_spm > 0 and (time.time()-getattr(gait,"_cadence_last_updated",0))<20
                    gait_speed_ms=None
                    if cadence_fresh and len(gait._strides)>0:
                        avg_stride=np.mean(gait._strides)
                        stride_len=client.step_length_ratio*(client.resident_height_cm/100.0)
                        # avg_stride is a full 2-step gait cycle duration; stride_len is a
                        # single-step length, so distance covered per cycle is 2*stride_len
                        gait_speed_ms=(2*stride_len)/avg_stride if avg_stride>0 else None
                    elif cadence_fresh:
                        # Fallback: estimate from cadence alone using average stride length
                        stride_len=client.step_length_ratio*(client.resident_height_cm/100.0)
                        stride_time=60.0/gait.cadence_spm
                        gait_speed_ms=stride_len/stride_time if stride_time>0 else None
                    posture=compute_posture(kp) if person_present and kp is not None else {}
                    payload={
                        "date":datetime.now().strftime("%Y-%m-%d"),
                        "camera_mode":"rtsp" if isinstance(src,str) else "usb",
                        "room_id": client.room_id,
                        "cadence_spm": round(gait.cadence_spm,1) if cadence_fresh else None,
                        "asymmetry_pct":round(gait.asymmetry_pct,1) if (cadence_fresh and gait.asymmetry_pct and gait.asymmetry_pct<=40) else None,
                        "gait_speed_ms":round(gait_speed_ms,3) if gait_speed_ms else None,
                        "stride_variability":round(gait.stride_variability,2) if gait.stride_variability else None,
                        "arm_swing_asymmetry":round(gait.arm_swing_asymmetry,2) if gait.arm_swing_asymmetry else None,
                        "step_width":round(gait.step_width_px,2) if gait.step_width_px else None,
                        "cadence_variability":round(gait.cadence_variability,2) if gait.cadence_variability else None,
                        "stride_count":gait._stride_count,
                        **posture,
                    }

                    # Gait accuracy instrumentation — printed every sync cycle regardless
                    # of whether anything gets sent, so a frozen/None reading is visible
                    # alongside the raw numbers that produced it.
                    strides_this_cycle = gait._stride_count - last_sync_stride_count
                    last_sync_stride_count = gait._stride_count
                    _last_upd = getattr(gait, "_cadence_last_updated", None)
                    cadence_age_str = f"{time.time()-_last_upd:.1f}" if _last_upd else "never"
                    _dbg_print(f"[GAIT_DBG] heel_strikes_since_sync={strides_this_cycle} "
                          f"raw_stride_intervals_s={[round(s,3) for s in gait._strides]} "
                          f"cadence_recomputed_this_cycle={strides_this_cycle > 0} "
                          f"cadence_fresh={cadence_fresh} cadence_age_s={cadence_age_str} "
                          f"resident_height_cm_assumed={client.resident_height_cm} "
                          f"body_scale_px={locals().get('bscale')}")

                    if any(v is not None for k,v in payload.items() if k not in ("date","camera_mode","stride_count")):
                        _win = {p for p in globals().get('_PIDS_WIN', set()) if p}
                        globals()['_PIDS_WIN'] = set()
                        _rp = getattr(client, 'resident_pid', None)
                        _mixed = len(_win) > 1
                        if not _mixed and (_rp is None or _win == {_rp}):
                            client.sync_camera(payload)
                        print(f"[SYNC] who={sorted(_win)} mixed={_mixed} cadence={payload.get('cadence_spm')} speed={payload.get('gait_speed_ms')} posture={payload.get('posture_score')}")

                        if main_pid and payload.get('cadence_spm') and not _mixed and main_pid in _win:
                            _gs = payload.get('gait_speed_ms')
                            _hp = (getattr(client, 'person_heights', None) or {}).get(main_pid)
                            if _gs and _hp and client.resident_height_cm:
                                # HEIGHT_PER_PERSON_V1: their own height, not a scaled guess
                                _gs = round(_gs * _hp / client.resident_height_cm, 3)
                            elif _gs and _rp and main_pid != _rp:
                                try:
                                    import person_hook as _ph2
                                    _a, _b = _ph2._body_ratio(main_pid), _ph2._body_ratio(_rp)
                                    _gs = round(_gs * _a / _b, 3) if (_a and _b) else None
                                except Exception:
                                    _gs = None
                            try:
                                client._post(f"/persons/{main_pid}/record", {
                                    'gait_speed_ms': _gs,
                                    'cadence_spm': payload.get('cadence_spm'),
                                    'posture_score': payload.get('posture_score'),
                                    'asymmetry_pct': payload.get('asymmetry_pct'),
                                })
                            except Exception:
                                pass

                if now-last_hb>=HEARTBEAT_SEC:
                    last_hb=now
                    client.heartbeat(person_present, cur_fps,
                                     "rtsp" if isinstance(src,str) else "usb",
                                     person_count=person_count)

                if now - last_snapshot >= 2.0 and frame is not None:
                    last_snapshot = now
                    client.post_snapshot(frame)

                if args.debug:
                    disp=frame.copy()
                    if kp is not None:
                        for i in range(len(kp)):
                            if kp[i,2]>=CONF_THRESHOLD:
                                cv2.circle(disp,(int(kp[i,0]),int(kp[i,1])),4,(0,255,0),-1)
                    cv2.putText(disp,f"{activity.state.upper()} | fall:{fall.state} | fps:{cur_fps:.0f}",(10,30),cv2.FONT_HERSHEY_SIMPLEX,0.7,(0,255,255),2)
                    cv2.imshow("VIGIL",disp)
                    if cv2.waitKey(1)&0xFF==ord('q'): break

                elapsed=time.time()-now
                time.sleep(max(0,(1.0/TARGET_FPS)-elapsed))
            except Exception as e:
                print(f"[ERROR] Frame processing failed: {e}")
                time.sleep(0.5)
                continue

    except KeyboardInterrupt:
        print("\n[SHUTDOWN] Stopping")
    finally:
        cap.release()
        if args.debug: cv2.destroyAllWindows()

if __name__=="__main__":
    main()
