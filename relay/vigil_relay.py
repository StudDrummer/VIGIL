#!/usr/bin/env python3
"""
VIGIL relay box: forwards the video of one or more Tapo cameras to VIGIL Cloud.

Runs on a Raspberry Pi Zero 2 W on the same Wi-Fi as the camera. It does no
AI and stores no video: it finds the camera, then copies its stream to the
cloud, encrypted (SRT with a per-camera passphrase). If SRT cannot get out of
the network, it falls back to RTMP. Anything that fails is retried forever.

MULTI_CAM_V1: the box belongs to one camera (its card and sticker), and VIGIL Cloud can
give it more: each report to the cloud is answered with the list of extra cameras the
family put on this box. Every camera has its own worker, its own stream key and its own
report, so a camera that is unplugged or refused never stops the others.

Settings: /etc/vigil-relay.env (written by install.sh from the cloud's
relay_<camera>.env plus the Tapo camera account).

The green light on the board tells a non-technical person what is happening:
  steady on        sending video to VIGIL
  slow blink       cannot find the camera on the Wi-Fi
  fast blink       found the camera but cannot reach VIGIL Cloud (internet)
  double blink     Wi-Fi setup mode: join "VIGIL-Setup" on a phone
"""
import ipaddress
import json
import re
import os
import socket
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor

ENV_FILE = os.environ.get("VIGIL_RELAY_ENV", "/etc/vigil-relay.env")
STATE_DIR = os.environ.get("VIGIL_RELAY_STATE", "/var/lib/vigil-relay")
STATUS_FILE = os.path.join(STATE_DIR, "status.json")


def load_env(path=ENV_FILE):
    cfg = {}
    try:
        with open(path) as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    k, v = line.split("=", 1)
                    cfg[k.strip()] = v.strip()
    except OSError:
        pass
    cfg.update({k: v for k, v in os.environ.items() if k.startswith("VIGIL_")})
    return default_camera_account(cfg)


def default_camera_account(cfg):
    """CAMERA_ACCOUNT_V2: every box knows its camera's account without being told: username
    "vigilcam", password = the setup code on the card (letters and digits, capitals). The family
    types those two into Tapo once (the app shows them), and nothing has to be sent to the box,
    copied between phones, or set again after a power cut, a new Wi-Fi or a reinstall.
    An account saved earlier (VIGIL_TAPO_USER/PASS) still wins."""
    if not (cfg.get("VIGIL_TAPO_USER") and cfg.get("VIGIL_TAPO_PASS")) and not cfg.get("VIGIL_SOURCE_URL"):
        code = "".join(ch for ch in cfg.get("VIGIL_SETUP_CODE", "") if ch.isalnum()).upper()
        if len(code) >= 8:
            cfg["VIGIL_TAPO_USER"], cfg["VIGIL_TAPO_PASS"], cfg["VIGIL_TAPO_DEFAULT"] = "vigilcam", code, "1"
    return cfg


def log(msg):
    print("[relay] %s %s" % (time.strftime("%Y-%m-%d %H:%M:%S"), msg), flush=True)


# ------------------------------------------------------------------ status light
class Light:
    PATTERNS = {"ok": None, "no_camera": (1.0, 1.0), "no_cloud": (0.15, 0.15),
                "setup": "double", "starting": (0.5, 0.5)}

    WORST = ("setup", "no_cloud", "no_camera", "starting")   # MULTI_CAM_V1: one light, the worst camera wins
    LOCATE_UNTIL = 0.0          # LOCATE_V1: "Find this box" in the app: a quick triple flash for a minute

    def __init__(self):
        self.state = "starting"
        self._cams, self._lock = {}, threading.Lock()
        self.path = None
        for name in ("ACT", "led0"):
            p = "/sys/class/leds/%s" % name
            if os.path.isdir(p):
                self.path = p
                break
        if self.path:
            try:
                with open(self.path + "/trigger", "w") as f:
                    f.write("none")
            except OSError:
                self.path = None
        # On a Pi 3 the red power light sits next to the green one under the box's light pipe:
        # turn it off so the dot on the lid shows only VIGIL's status. (A Zero has no power light.)
        for name in ("PWR", "led1"):
            p = "/sys/class/leds/%s" % name
            if os.path.isdir(p):
                try:
                    with open(p + "/trigger", "w") as f:
                        f.write("none")
                    with open(p + "/brightness", "w") as f:
                        f.write("0")
                except OSError:
                    pass
                break
        threading.Thread(target=self._run, daemon=True).start()

    def show(self, cam, state):
        """MULTI_CAM_V1: what one camera is doing (None: that camera left this box)."""
        with self._lock:
            if state is None:
                self._cams.pop(cam, None)
            else:
                self._cams[cam] = state
            now = set(self._cams.values())
            self.state = next((w for w in self.WORST if w in now), "ok")

    def _set(self, on):
        if not self.path:
            return
        try:
            with open(self.path + "/brightness", "w") as f:
                # The Zero 2 W's ACT LED is active-low on some kernels; "on" means lit either way here.
                f.write("1" if on else "0")
        except OSError:
            pass

    def _run(self):
        while True:
            if time.time() < Light.LOCATE_UNTIL:
                for _ in range(3):
                    self._set(True); time.sleep(0.07); self._set(False); time.sleep(0.07)
                time.sleep(0.5)
                continue
            p = self.PATTERNS.get(self.state)
            if p is None:
                self._set(True); time.sleep(0.5)
            elif p == "double":
                for _ in range(2):
                    self._set(True); time.sleep(0.12); self._set(False); time.sleep(0.12)
                time.sleep(0.8)
            else:
                self._set(True); time.sleep(p[0]); self._set(False); time.sleep(p[1])


class CamLight:
    """MULTI_CAM_V1: one camera's share of the box's light; used exactly like the Light itself."""
    def __init__(self, light, cam):
        self.__dict__.update(_light=light, _cam=cam, state="starting")
        light.show(cam, "starting")

    def __setattr__(self, k, v):
        self.__dict__[k] = v
        if k == "state":
            self._light.show(self._cam, v)

    def leave(self):
        self._light.show(self._cam, None)


def box_health():
    """HEALTH_V1: power and temperature go to the cloud with every report, so a weak charger or a box
    cooking in a cupboard shows up at home before it causes Wi-Fi drops."""
    out = {}
    for p in ("/sys/devices/platform/soc/soc:firmware/get_throttled", "/sys/devices/platform/soc/soc:firmware/raspberrypi-hwmon/throttled"):
        try:
            with open(p) as f:
                v = int(f.read().strip(), 16)
            out["power_low_now"] = bool(v & 0x1)
            out["power_low_since_boot"] = bool(v & 0x10000)
            break
        except (OSError, ValueError):
            pass
    try:
        with open("/sys/class/thermal/thermal_zone0/temp") as f:
            out["temp_c"] = round(int(f.read()) / 1000.0)
    except (OSError, ValueError):
        pass
    return out


_REPORT = {"last": 0.0, "state": None}
OPEN_SETUP_FLAG = "/run/vigil-relay/open-setup"
ADD_WIFI_FILE = "/run/vigil-relay/add-wifi.json"


def wifi_info():
    try:
        out = subprocess.run(["iw", "dev", "wlan0", "link"], capture_output=True, text=True, timeout=4).stdout
        ssid = sig = None
        for line in out.splitlines():
            line = line.strip()
            if line.startswith("SSID:"):
                ssid = line.split(":", 1)[1].strip()
            elif line.startswith("signal:"):
                sig = int(float(line.split()[1]))
        return ssid, sig
    except Exception:
        return None, None


def code_version():
    """AUTOUPDATE_V1: the code this box runs (written by the installer and the updater)."""
    try:
        with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "VERSION")) as f:
            return f.read().strip()[:12]
    except OSError:
        return None


# MULTI_CAM_V1: what the cloud last said about this box
MAX_EXTRA = 3                                      # with the box's own camera: 4 (the cloud enforces it too)
EXTRA_FILE = os.path.join(STATE_DIR, "extra_cameras.json")
_EXTRA = {"list": []}                              # the extra cameras this box carries
_STANDBY = {"on": False}                           # its own camera is carried by another box
_STOPPED = set()                                   # extra cameras the cloud says are no longer ours
_REPORTS = {}                                      # extra camera id -> {"last", "state"}
_IN_USE = {}                                       # camera id -> address it is being read from
_SEARCH = threading.Lock()                         # one search of the home network at a time


def valid_extra(items):
    """Only complete, well-formed entries: these values go into addresses and file names."""
    out = []
    for c in items if isinstance(items, list) else []:
        if not isinstance(c, dict):
            continue
        ok = all(isinstance(c.get(k), str) and c[k] and re.fullmatch(r"[A-Za-z0-9_.~-]{1,128}", c[k])
                 for k in ("id", "stream_user", "stream_pass", "srt_passphrase"))
        code = "".join(ch for ch in str(c.get("setup_code") or "") if ch.isalnum()).upper()
        if ok and len(code) >= 8 and c["id"] not in [o["id"] for o in out]:
            out.append(dict({k: c[k] for k in ("id", "stream_user", "stream_pass", "srt_passphrase")},
                            setup_code=code, rtmp=str(c.get("rtmp") or "")))
    return out[:MAX_EXTRA]


def set_extra(items):
    """The cloud's list, kept on the box so it also works after a power cut with the internet down."""
    new = valid_extra(items)
    _STOPPED.difference_update({c["id"] for c in new})        # the list is the truth; "stop" is only quicker
    if new == _EXTRA["list"]:
        return False
    _EXTRA["list"] = new
    try:
        os.makedirs(STATE_DIR, exist_ok=True)
        fd = os.open(EXTRA_FILE + ".tmp", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            json.dump(new, f)
        os.replace(EXTRA_FILE + ".tmp", EXTRA_FILE)
    except OSError:
        pass
    log("this box now also carries: %s" % (", ".join(c["id"] for c in new) or "nothing extra"))
    return True


def load_extra():
    try:
        with open(EXTRA_FILE) as f:
            _EXTRA["list"] = valid_extra(json.load(f))
    except (OSError, ValueError):
        pass


def extra_cfg(cam_id):
    """The settings of one extra camera, or None when it has left this box. Its Tapo camera account is
    vigilcam and its own setup code, so the box can tell the home's cameras apart by their accounts."""
    c = next((x for x in _EXTRA["list"] if x["id"] == cam_id), None)
    if not c or cam_id in _STOPPED:
        return None
    cfg = {k: v for k, v in load_env().items()
           if k not in ("VIGIL_TAPO_IP", "VIGIL_TAPO_MAC", "VIGIL_SOURCE_URL", "VIGIL_TAPO_DEFAULT", "VIGIL_RTMP_FALLBACK")}
    cfg.update(VIGIL_BOX_ID=cfg.get("VIGIL_CAMERA_ID", ""), VIGIL_CAMERA_ID=c["id"], VIGIL_STREAM_USER=c["stream_user"],
               VIGIL_STREAM_PASS=c["stream_pass"], VIGIL_SRT_PASSPHRASE=c["srt_passphrase"], VIGIL_SETUP_CODE=c["setup_code"],
               VIGIL_TAPO_USER="vigilcam", VIGIL_TAPO_PASS=c["setup_code"], VIGIL_EXTRA="1")
    if c["rtmp"].startswith("rtmp://"):
        cfg["VIGIL_RTMP_FALLBACK"] = c["rtmp"]
    return cfg


_ANSWER = {}                                       # extra camera id -> (when asked, wait?)


def wait_for_turn(cfg, ip, leave):
    """HANDOVER_V1: two boxes sending one camera knock each other off the video server without end. An extra
    camera is sent only once the cloud says its own box has stopped. No answer at all: send anyway."""
    cam, t0 = cfg["VIGIL_CAMERA_ID"], time.time()
    told = False
    while not leave():
        report({"state": "found", "camera": ip}, cfg)
        time.sleep(1)
        at, wait = _ANSWER.get(cam, (0, False))
        if at < t0 - 0.01:
            if time.time() - t0 > 15:
                return True
        elif not wait:
            return True
        elif not told:
            told = True
            log("%s: found; waiting for its own box to stop sending" % cam)
    return False


# BOX_KEY_V1: a secret this box makes by itself, the first time it runs. It is in no settings file and on no card,
# so a copy of the settings cannot pass for this box. Without it (a full or broken memory card) the box still sends
# its video; only its reports may be refused.
KEY_FILE = os.path.join(STATE_DIR, "box.key")
_KEY = {"value": None, "refused": 0.0}
_KEY_LOCK = threading.Lock()


def box_key():
    with _KEY_LOCK:
        if _KEY["value"]:
            return _KEY["value"]
        have = _read(KEY_FILE)
        if have and re.fullmatch(r"[0-9a-f]{64}", have):
            _KEY["value"] = have
            return have
        new = os.urandom(32).hex()
        try:                                       # on the card, whole, before anyone hears it: a power cut cannot lose it
            os.makedirs(STATE_DIR, exist_ok=True)
            fd = os.open(KEY_FILE + ".tmp", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w") as f:
                f.write(new)
                f.flush()
                os.fsync(f.fileno())
            os.replace(KEY_FILE + ".tmp", KEY_FILE)
            d = os.open(STATE_DIR, os.O_RDONLY)
            try:
                os.fsync(d)
            finally:
                os.close(d)
        except OSError as e:
            log("could not save this box's own key (%s)" % e)
            return None
        _KEY["value"] = new
        return new


def report(kw, cam=None):
    """SETUP_LIVE_V1: tell VIGIL Cloud how far the box got, at most every 10 s
    (at once when the state changes). Never blocks the relay.
    cam: the settings of an extra camera (MULTI_CAM_V1); without it, the box's own."""
    cfg = cam or load_env()
    host, key, cam_id = cfg.get("VIGIL_CLOUD_HOST"), cfg.get("VIGIL_STREAM_PASS"), cfg.get("VIGIL_CAMERA_ID")
    now = time.time()
    extra = cfg.get("VIGIL_EXTRA") == "1"
    last = _REPORTS.setdefault(cam_id, {"last": 0.0, "state": None}) if extra else _REPORT
    if not (host and key and cam_id) or (kw.get("state") == last["state"] and now - last["last"] < (3 if kw.get("state") == "found" else 10)):
        return
    last.update(last=now, state=kw.get("state"))

    def _go():
        try:
            import urllib.error
            import urllib.request
            ssid, sig = wifi_info()
            body = json.dumps({"state": kw.get("state"), "camera": kw.get("camera"), "mode": kw.get("mode"),
                               "wifi": ssid, "signal_dbm": sig, "version": 3, "code": code_version(),
                               "box": cfg.get("VIGIL_BOX_ID") or cam_id, **box_health()}).encode()
            req = urllib.request.Request("https://%s/relay/%s/status" % (host, cam_id), data=body,
                                         headers=dict({"Content-Type": "application/json", "X-Relay-Key": key},
                                                      **({"X-Box-Key": box_key()} if box_key() else {})))
            try:
                reply = urllib.request.urlopen(req, timeout=8).read()
            except urllib.error.HTTPError as e:
                if e.code == 403 and time.time() - _KEY["refused"] > 3600:
                    _KEY["refused"] = time.time()
                    log("VIGIL Cloud refused this box's key (a new memory card needs: vigilctl.py reset-box %s)" % cam_id)
                raise
            # OPEN_SETUP_V1: the owner asked, in the app, to change this box's Wi-Fi or camera:
            # wifi_setup.py opens the box's setup Wi-Fi for 15 minutes.
            rj = json.loads(reply.decode() or "{}")
            # MULTI_CAM_V1: an older cloud sends none of these, and then nothing changes
            if extra:
                _ANSWER[cam_id] = (now, bool(rj.get("wait")))
                if rj.get("stop"):
                    _STOPPED.add(cam_id)
            else:
                if "cameras" in rj:
                    set_extra(rj["cameras"])
                if "standby" in rj and bool(rj["standby"]) != _STANDBY["on"]:
                    _STANDBY["on"] = bool(rj["standby"])
                    log("this box's own camera is now carried by another box" if _STANDBY["on"] else "this box carries its own camera again")
            # WIFI_FROM_APP_V1: a Wi-Fi saved from the app; wifi_setup.py (root) adds it to the box
            if rj.get("add_wifi"):
                os.makedirs(os.path.dirname(ADD_WIFI_FILE), exist_ok=True)
                fd = os.open(ADD_WIFI_FILE + ".tmp", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
                with os.fdopen(fd, "w") as f:
                    json.dump(rj["add_wifi"], f)
                os.replace(ADD_WIFI_FILE + ".tmp", ADD_WIFI_FILE)
                log("the VIGIL app sent %d Wi-Fi network(s) to save" % len(rj["add_wifi"]))
            if rj.get("locate"):
                Light.LOCATE_UNTIL = time.time() + 60
                log("the VIGIL app asked to find this box: flashing the light for a minute")
            if rj.get("open_setup"):
                os.makedirs(os.path.dirname(OPEN_SETUP_FLAG), exist_ok=True)
                with open(OPEN_SETUP_FLAG, "w") as f:
                    f.write(str(int(time.time())))
                log("the VIGIL app asked to change this box's Wi-Fi or camera: opening setup")
        except Exception:
            pass
    threading.Thread(target=_go, daemon=True).start()


def _state_path(name, cfg=None):
    """MULTI_CAM_V1: camera.json for the box's own camera, camera.home03.json for an extra one."""
    if cfg and cfg.get("VIGIL_EXTRA") == "1":
        a, dot, b = name.partition(".")
        name = "%s.%s%s%s" % (a, cfg["VIGIL_CAMERA_ID"], dot, b)
    return os.path.join(STATE_DIR, name)


def write_status(_cfg=None, **kw):
    report(kw, _cfg) if _cfg else report(kw)
    kw["at"] = time.strftime("%Y-%m-%d %H:%M:%S")
    path = _state_path("status.json", _cfg) if _cfg else STATUS_FILE
    try:
        os.makedirs(STATE_DIR, exist_ok=True)
        with open(path + ".tmp", "w") as f:
            json.dump(kw, f)
        os.replace(path + ".tmp", path)
    except OSError:
        pass


# ------------------------------------------------------------------ finding the camera
def local_networks():
    """IPv4 /24 networks this box is on (skips loopback and the setup hotspot)."""
    nets = set()
    try:
        out = subprocess.run(["ip", "-4", "-o", "addr", "show"], capture_output=True, text=True, timeout=5).stdout
        for line in out.splitlines():
            parts = line.split()
            if len(parts) >= 4 and parts[1] != "lo":
                iface = ipaddress.ip_interface(parts[3])
                net = ipaddress.ip_network("%s/24" % iface.ip, strict=False)
                if not str(net).startswith("10.42.0."):       # our own setup hotspot
                    nets.add(net)
    except Exception:
        pass
    return sorted(nets)


def port_open(ip, port=554, timeout=0.6):
    try:
        with socket.create_connection((str(ip), port), timeout=timeout):
            return True
    except OSError:
        return False


def rtsp_url(cfg, ip):
    return "rtsp://%s:%s@%s:554/%s" % (cfg.get("VIGIL_TAPO_USER", ""), cfg.get("VIGIL_TAPO_PASS", ""), ip,
                                       cfg.get("VIGIL_TAPO_STREAM", "stream1"))


def is_camera(cfg, ip):
    """True if this address answers as an RTSP camera with our camera account."""
    try:
        r = subprocess.run(["ffprobe", "-v", "error", "-rtsp_transport", "tcp", "-rw_timeout", "12000000",
                            "-select_streams", "v:0", "-show_entries", "stream=codec_name,width,height",
                            "-of", "json", rtsp_url(cfg, ip)], capture_output=True, text=True, timeout=25)
        info = json.loads(r.stdout or "{}").get("streams") or []
        return bool(info), (info[0] if info else {})
    except Exception:
        return False, {}


# Some home routers (and some cameras in power save) drop the "who has this
# address?" question (ARP), so a device on Wi-Fi gets "No route to host" even
# though the camera is right there. The camera still announces itself now and
# then (its own ARP and multicast), so the relay listens for that, learns the
# camera's hardware address, and tells Linux the answer directly ("pins" it).
ARP_LISTEN_S = float(os.environ.get("VIGIL_ARP_LISTEN_S", "90"))
_pinned = set()


def iface_for(ip):
    try:
        out = subprocess.run(["ip", "route", "get", str(ip)], capture_output=True, text=True, timeout=5).stdout.split()
        return out[out.index("dev") + 1]
    except Exception:
        return None


def neigh_mac(ip):
    """The hardware address Linux has for ip right now, or None."""
    try:
        out = subprocess.run(["ip", "neigh", "show", str(ip)], capture_output=True, text=True, timeout=5).stdout.split()
        if "lladdr" in out and "FAILED" not in out and "INCOMPLETE" not in out:
            return out[out.index("lladdr") + 1].lower()
    except Exception:
        pass
    return None


def neigh_table():
    """{ip: mac} for every address Linux currently has a good answer for."""
    table = {}
    try:
        out = subprocess.run(["ip", "-4", "neigh", "show"], capture_output=True, text=True, timeout=5).stdout
        for line in out.splitlines():
            w = line.split()
            if w and "lladdr" in w and "FAILED" not in w and "INCOMPLETE" not in w:
                table[w[0]] = w[w.index("lladdr") + 1].lower()
    except Exception:
        pass
    return table


def pin(ip, mac):
    dev = iface_for(ip)
    if not dev or not mac:
        return False
    r = subprocess.run(["ip", "neigh", "replace", str(ip), "lladdr", mac, "dev", dev, "nud", "permanent"],
                       capture_output=True, text=True, timeout=5)
    if r.returncode == 0:
        _pinned.add(str(ip))
        return True
    return False


def unpin(ip):
    if str(ip) in _pinned:
        dev = iface_for(ip)
        if dev:
            subprocess.run(["ip", "neigh", "del", str(ip), "dev", dev], capture_output=True, timeout=5)
        _pinned.discard(str(ip))


def parse_frame(frame, nets):
    """(ip, mac) of the sender of one Ethernet frame, if it is an ARP packet or an
    IPv4 broadcast/multicast from a device on our networks."""
    if len(frame) < 34:
        return None
    etype = int.from_bytes(frame[12:14], "big")
    mac = None
    ip = None
    if etype == 0x0806 and len(frame) >= 42:
        mac = frame[22:28]
        ip = ipaddress.IPv4Address(frame[28:32])
    elif etype == 0x0800 and (frame[0] & 1):          # multicast or broadcast destination
        mac = frame[6:12]
        ip = ipaddress.IPv4Address(frame[26:30])
    if ip is None or mac == b"\x00" * 6 or (mac[0] & 1) or ip.is_unspecified:
        return None
    if not any(ip in n for n in nets):
        return None
    return str(ip), ":".join("%02x" % b for b in mac)


def listen_for_devices(seconds, nets):
    """Listen quietly and return {ip: mac} for every device heard announcing itself."""
    seen = {}
    try:
        s = socket.socket(socket.AF_PACKET, socket.SOCK_RAW, socket.htons(0x0003))
    except (OSError, AttributeError) as e:
        log("cannot listen for devices (%s)" % e)
        return seen
    s.settimeout(1.0)
    end = time.time() + seconds
    try:
        while time.time() < end:
            try:
                frame, addr = s.recvfrom(2048)
            except socket.timeout:
                continue
            if len(addr) > 2 and addr[2] == 4:          # our own outgoing packet
                continue
            got = parse_frame(frame, nets)
            if got:
                seen[got[0]] = got[1]
    finally:
        s.close()
    return seen


def _own(cfg):
    """None for the box's own camera, the settings for an extra one."""
    return cfg if cfg and cfg.get("VIGIL_EXTRA") == "1" else None


def remember(ip, mac, cfg=None):
    try:
        os.makedirs(STATE_DIR, exist_ok=True)
        with open(_state_path("camera.json", cfg), "w") as f:
            json.dump({"ip": ip, "mac": mac}, f)
        with open(_state_path("camera_ip", cfg), "w") as f:
            f.write(ip)
    except OSError:
        pass


def remembered(cfg=None):
    try:
        with open(_state_path("camera.json", cfg)) as f:
            d = json.load(f)
        return d.get("ip"), (d.get("mac") or "").lower() or None
    except (OSError, ValueError):
        return _read(_state_path("camera_ip", cfg)), None


def _try(cfg, ip, mac=None):
    """Is the camera at ip? With a mac, pin it first so a lost ARP answer cannot stop us."""
    pinned_now = False
    if mac and neigh_mac(ip) != mac:
        pinned_now = pin(ip, mac)
    if port_open(ip):
        ok, info = is_camera(cfg, ip)
        if ok:
            remember(ip, mac or neigh_mac(ip), *([cfg] if _own(cfg) else []))
            return True, info
    if pinned_now:
        unpin(ip)
    return False, {}


def own_ips():
    try:
        out = subprocess.run(["ip", "-4", "-o", "addr", "show"], capture_output=True, text=True, timeout=5).stdout
        return [l.split()[3].split("/")[0] for l in out.splitlines() if len(l.split()) >= 4]
    except Exception:
        return []


def gateway():
    try:
        out = subprocess.run(["ip", "route", "show", "default"], capture_output=True, text=True, timeout=5).stdout.split()
        return out[out.index("via") + 1]
    except Exception:
        return None


def sweep_for_mac(cfg, mac, nets, skip=()):
    """The camera's hardware address is known but not its address (it may have
    changed). Point every address that has no owner at the camera's hardware
    address for a moment: only the camera's real address will answer."""
    hosts = [str(h) for n in nets for h in n.hosts()]
    known = neigh_table()
    free = [h for h in hosts if h not in skip and not known.get(h)]
    dev = iface_for(free[0]) if free else None
    if not dev:
        return None, {}
    cmds = "".join("neigh replace %s lladdr %s dev %s nud permanent\n" % (h, mac, dev) for h in free)
    subprocess.run(["ip", "-batch", "-"], input=cmds, capture_output=True, text=True, timeout=30)
    _pinned.update(free)
    try:
        open_ips = []
        for workers, wait in ((32, 3.0), (8, 6.0)):      # second, slower pass for a weak Wi-Fi link
            with ThreadPoolExecutor(max_workers=workers) as ex:
                open_ips = [h for h, ok in zip(free, ex.map(lambda h: port_open(h, timeout=wait), free)) if ok]
            if open_ips:
                break
        for ip in open_ips:
            ok, info = is_camera(cfg, ip)
            if ok:
                _pinned.discard(ip)                  # keep this one
                remember(ip, mac, *([cfg] if _own(cfg) else []))
                return ip, info
        return None, {}
    finally:
        rest = [h for h in free if h in _pinned]
        cmds = "".join("neigh del %s dev %s\n" % (h, dev) for h in rest)
        subprocess.run(["ip", "-batch", "-"], input=cmds, capture_output=True, text=True, timeout=30)
        _pinned.difference_update(rest)


def find_camera(cfg):
    r_ip, r_mac = remembered(cfg) if _own(cfg) else remembered()
    mac_cfg = (cfg.get("VIGIL_TAPO_MAC") or "").lower().replace("-", ":") or None
    known_mac = mac_cfg or r_mac
    candidates = []
    for ip in (cfg.get("VIGIL_TAPO_IP"), r_ip):
        if ip and ip not in candidates:
            candidates.append(ip)
    # 1. the address we know, pinned to the camera's hardware address if we know it
    for ip in candidates:
        ok, info = _try(cfg, ip, known_mac)
        if ok:
            return ip, info
    for ip in candidates:                       # a stale pin must not block normal lookup
        if ip not in _others(cfg):
            unpin(ip)
    with _SEARCH:                               # MULTI_CAM_V1: workers search one after the other
        ip, info, open_ips = _search(cfg, known_mac)
    if ip:
        return ip, info
    return _listen(cfg, known_mac, open_ips)


def _others(cfg):
    """Addresses other cameras of this box are being read from right now."""
    return {ip for cam, ip in list(_IN_USE.items()) if cam != cfg.get("VIGIL_CAMERA_ID")}


def _search(cfg, known_mac):
    # 2. ordinary scan of the home network
    nets = local_networks()
    hosts = [str(h) for n in nets for h in n.hosts()]
    with ThreadPoolExecutor(max_workers=64) as ex:
        open_ips = [h for h, ok in zip(hosts, ex.map(port_open, hosts)) if ok]
    for ip in open_ips:
        if ip in _others(cfg):
            continue
        ok, info = _try(cfg, ip)
        if ok:
            return ip, info, open_ips
    # 3. we know the camera's hardware address: find which address it has now
    if known_mac:
        log("camera not answering address lookups; searching by its hardware address %s" % known_mac)
        mine = set(own_ips()) | _others(cfg)
        ip, info = sweep_for_mac(cfg, known_mac, nets, skip=mine | {gateway()})
        if ip:
            log("found the camera at %s by its hardware address; address pinned" % ip)
            return ip, info, open_ips
    return None, {}, open_ips


def _listen(cfg, known_mac, open_ips):
    nets = local_networks()
    # 4. listen for the camera announcing itself
    log("camera not answering address lookups; listening for it for %.0f s" % ARP_LISTEN_S)
    heard = listen_for_devices(ARP_LISTEN_S, nets)
    mine = set(own_ips()) | {gateway()} | _others(cfg)
    order = sorted(heard.items(), key=lambda kv: (kv[1] != known_mac, kv[0]))   # known camera first
    for ip, mac in order:
        if ip in mine or ip in open_ips:
            continue
        ok, info = _try(cfg, ip, mac)
        if ok:
            log("found the camera at %s (%s) by listening; address pinned" % (ip, mac))
            return ip, info
    log("heard %d devices, none was the camera" % len(heard))
    return None, {}


def _read(path):
    try:
        with open(path) as f:
            return f.read().strip()
    except OSError:
        return None


# ------------------------------------------------------------------ sending
def srt_target(cfg):
    sid = "publish:%s:%s:%s" % (cfg["VIGIL_CAMERA_ID"], cfg["VIGIL_STREAM_USER"], cfg["VIGIL_STREAM_PASS"])
    return ("srt://%s:%s?streamid=%s&passphrase=%s&pbkeylen=16&latency=400000&mode=caller"
            % (cfg["VIGIL_CLOUD_HOST"], cfg.get("VIGIL_SRT_PORT", "8890"), sid, cfg["VIGIL_SRT_PASSPHRASE"]))


# FFMPEG7_V1: newer ffmpeg (7.x, Raspberry Pi OS Trixie) refuses an input option
# the stream does not use ("Option not found"); -rw_timeout is not used by RTSP.
# The RTSP socket timeout is -timeout. If a build rejects even that, drop it.
_FF = {"timeout": True}


def ffmpeg_cmd(cfg, ip, mode):
    src = cfg.get("VIGIL_SOURCE_URL") or rtsp_url(cfg, ip)
    inp = (["-rtsp_transport", "tcp"] + (["-timeout", "10000000"] if _FF["timeout"] else [])) \
        if src.startswith("rtsp") else ["-re", "-stream_loop", "-1"]
    base = ["ffmpeg", "-hide_banner", "-loglevel", "warning", "-nostdin", "-nostats",
            "-progress", "pipe:1", "-stats_period", "2"] + inp + ["-i", src,
            "-map", "0:v:0", "-c:v", "copy", "-an"]
    if mode == "srt":
        return base + ["-f", "mpegts", srt_target(cfg)]
    return base + ["-f", "flv", cfg["VIGIL_RTMP_FALLBACK"]]


STALL_S = float(os.environ.get("VIGIL_STALL_S", "20"))
STALL_GRACE_S = float(os.environ.get("VIGIL_STALL_GRACE_S", "15"))


def stream(cfg, ip, mode, light, stop=None):
    """Run one ffmpeg until it stops, or until stop() says so (MULTI_CAM_V1). Returns seconds it ran.
    STALL_V1: ffmpeg reports progress every 2 s; if no new video moves for
    STALL_S seconds (a dead cloud connection, a frozen camera), it is stopped and
    the main loop reconnects. Its error output is read all the time, so a chatty
    ffmpeg can never fill the pipe and freeze."""
    t0 = time.time()
    log("sending camera %s to VIGIL Cloud by %s" % (ip, mode.upper()))
    p = subprocess.Popen(ffmpeg_cmd(cfg, ip, mode), stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    prog = {"last": time.time(), "value": None}
    errs = []

    def _out():
        for line in p.stdout:
            if line.startswith("total_size=") or line.startswith("out_time_us="):
                v = line.strip()
                if v != prog["value"]:
                    prog.update(value=v, last=time.time())

    def _err():
        for line in p.stderr:
            line = line.strip()
            if line:   # SECURITY_V1: camera and stream passwords never reach the log
                line = re.sub(r"://[^@/\s]+@", "://***@", line)
                line = re.sub(r"(pass(word)?|passphrase|user)=[^&\s]+", r"\1=***", line)
                errs.append(line[:200])
                del errs[:-20]
    threading.Thread(target=_out, daemon=True).start()
    threading.Thread(target=_err, daemon=True).start()
    marked = False
    stalled = False
    own = _own(cfg)
    while p.poll() is None:
        time.sleep(1)
        now = time.time()
        if stop and stop():
            p.terminate()
            try:
                p.wait(timeout=5)
            except Exception:
                p.kill()
            return max(now - t0, 8.0)
        if marked:
            msg = {"state": "sending", "camera": ip, "mode": mode}
            report(msg, own) if own else report(msg)
        if not marked and now - t0 > min(8, STALL_GRACE_S) and now - prog["last"] < 5:
            marked = True                      # running and moving after 8 s: the cloud accepted it
            light.state = "ok"
            write_status(*([own] if own else []), state="sending", camera=ip, mode=mode, since=time.strftime("%H:%M:%S"))
        if now - t0 > STALL_GRACE_S and now - prog["last"] > STALL_S:
            stalled = True
            log("no video moving for %.0f s; reconnecting" % (now - prog["last"]))
            p.terminate()
            try:
                p.wait(timeout=5)
            except Exception:
                p.kill()
            break
    time.sleep(0.3)
    last_err = errs[-1] if errs else ""
    ran = time.time() - t0
    log("stream stopped after %.0f s%s" % (ran, (": " + last_err) if last_err and not stalled else ""))
    if "Option not found" in last_err and _FF["timeout"]:
        _FF["timeout"] = False
        log("this ffmpeg does not take -timeout; retrying without it")
    if stalled and marked:
        return max(ran, 8.0)                   # a stall after working is not a sign SRT is blocked
    return ran


def internet_ok(cfg):
    try:
        socket.getaddrinfo(cfg["VIGIL_CLOUD_HOST"], 443)
        with socket.create_connection((cfg["VIGIL_CLOUD_HOST"], 443), timeout=5):
            return True
    except OSError:
        return False


def main():
    cfg = load_env()
    need = ["VIGIL_CAMERA_ID", "VIGIL_CLOUD_HOST", "VIGIL_STREAM_USER", "VIGIL_STREAM_PASS",
            "VIGIL_SRT_PASSPHRASE"]
    missing = [k for k in need if not cfg.get(k)]
    if missing:
        log("settings missing in %s: %s" % (ENV_FILE, ", ".join(missing)))
        sys.exit(2)
    load_extra()                                   # MULTI_CAM_V1
    light = Light()
    threading.Thread(target=run_extras, args=(light,), daemon=True).start()
    run_camera(load_env, CamLight(light, cfg["VIGIL_CAMERA_ID"]))


def run_extras(light):
    """MULTI_CAM_V1: one worker for every extra camera; started and stopped as the cloud's list changes."""
    workers = {}
    while True:
        want = {c["id"] for c in _EXTRA["list"] if c["id"] not in _STOPPED}
        for cam in want:
            if cam not in workers or not workers[cam].is_alive():      # new, or its worker died: start it
                t = threading.Thread(target=_extra_worker, args=(cam, light), daemon=True)
                workers[cam] = t
                t.start()
        for cam in [c for c, t in workers.items() if c not in want and not t.is_alive()]:
            workers.pop(cam)
        time.sleep(EXTRA_CHECK_S)


EXTRA_CHECK_S = 5.0


def _extra_worker(cam, light):
    me = CamLight(light, cam)
    log("%s: carried by this box" % cam)
    try:
        run_camera(lambda: extra_cfg(cam), me)
    except Exception as e:                         # never takes the other cameras down; started again in 5 s
        log("%s: %s" % (cam, type(e).__name__))
        time.sleep(5)
    finally:
        _IN_USE.pop(cam, None)
        me.leave()


def run_camera(get_cfg, light):
    """Find one camera and send its video, forever. Ends only when get_cfg() returns None (the camera left)."""
    cfg = get_cfg()
    if not cfg:
        return
    own = _own(cfg)
    say = [own] if own else []
    cam = cfg["VIGIL_CAMERA_ID"]

    def leave():
        return get_cfg() is None if own else _STANDBY["on"]
    mode = cfg.get("VIGIL_TRANSPORT", "srt")
    srt_fails = 0
    fallback_t = 0.0
    while True:
        cfg = get_cfg()
        if not cfg:
            return
        if not own and _STANDBY["on"]:             # another box carries this one's camera: stay reachable, send nothing
            _IN_USE.pop(cam, None)
            light.state = "ok"
            write_status(state="standby")
            time.sleep(10)
            continue
        if os.path.exists("/run/vigil-relay/setup-mode"):
            light.state = "setup"
            write_status(*say, state="wifi_setup")
            time.sleep(5)
            continue
        if not cfg.get("VIGIL_SOURCE_URL") and not (cfg.get("VIGIL_TAPO_USER") and cfg.get("VIGIL_TAPO_PASS")):
            light.state = "no_camera"         # APP_SETUP_V1: the VIGIL app sends the camera account. Slow
            # blink, not the setup double blink: with ONLINE_FIRST_V1 the box stays on the home Wi-Fi
            # here, and a double blink would tell the family to look for a setup Wi-Fi that is not on.
            write_status(*say, state="needs_camera_account")
            time.sleep(5)
            continue
        if cfg.get("VIGIL_SOURCE_URL"):       # any other camera or a test file: no search needed
            ip, info = "configured", {}
        else:
            ip, info = find_camera(cfg)
        if not ip:
            _IN_USE.pop(cam, None)
            light.state = "no_camera"
            write_status(*say, state="no_camera")
            log("%scamera not found on the Wi-Fi; looking again in %d s" % (cam + ": " if own else "", 60 if own else 20))
            for _ in range(60 if own else 20):     # an extra camera leaves the network quiet for the box's own
                if leave():
                    break
                time.sleep(1)
            continue
        if not internet_ok(cfg):
            light.state = "no_cloud"
            write_status(*say, state="no_internet", camera=ip)
            log("camera found at %s but VIGIL Cloud is unreachable; retrying in 15 s" % ip)
            time.sleep(15)
            continue
        _IN_USE[cam] = ip
        if own:
            if not wait_for_turn(cfg, ip, leave):
                continue
        else:
            report({"state": "found", "camera": ip})
        ran = stream(cfg, ip, mode, light, leave)
        if leave():
            continue
        if ran < 8:
            light.state = "no_cloud"
            if mode == "srt":
                srt_fails += 1
                if srt_fails >= 3 and cfg.get("VIGIL_RTMP_FALLBACK"):
                    log("SRT is blocked on this network; switching to RTMP")
                    mode = "rtmp"
                    fallback_t = time.time()
            time.sleep(5)
        else:
            srt_fails = 0
            time.sleep(2)
        if mode == "rtmp" and time.time() - fallback_t > 3600:
            mode = cfg.get("VIGIL_TRANSPORT", "srt")       # try encrypted again every hour
            srt_fails = 0


if __name__ == "__main__":
    main()
