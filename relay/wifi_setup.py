#!/usr/bin/env python3
"""
VIGIL relay Wi-Fi setup, for a home whose Wi-Fi the box does not know yet.

If the box has no working Wi-Fi 90 seconds after starting, or does not have
the camera account yet, it opens its own Wi-Fi network called "VIGIL-<camera>"
(for example VIGIL-home01). Its password is the setup code on the box's card,
without the dash. The VIGIL app joins it and sends the home Wi-Fi and the
camera account in one step (APP_SETUP_V1, JSON at http://10.42.0.1/api/...).
A browser page at http://10.42.0.1 still works as a fallback.

Uses NetworkManager (Raspberry Pi OS Bookworm and later).
"""
import html
import json
import os
import re
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs

FLAG = "/run/vigil-relay/setup-mode"
ENV_FILE = os.environ.get("VIGIL_RELAY_ENV", "/etc/vigil-relay.env")
NETWORKS = []
MSG = [""]
STATE = {"joining": None, "last_error": "", "joined": ""}


def load_env(path=None):
    cfg = {}
    try:
        with open(path or ENV_FILE) as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    k, v = line.split("=", 1)
                    cfg[k.strip()] = v.strip()
    except OSError:
        pass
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


def _code(cfg=None):
    return "".join(ch for ch in (cfg or load_env()).get("VIGIL_SETUP_CODE", "") if ch.isalnum()).upper()


def ssid_name(cfg=None):
    cid = (cfg or load_env()).get("VIGIL_CAMERA_ID", "")
    return ("VIGIL-%s" % cid) if cid else "VIGIL-Setup"


def hotspot_password(cfg=None):
    c = _code(cfg)
    return c if len(c) >= 8 else "vigilsetup"


def has_camera_account(cfg=None):
    cfg = cfg or load_env()
    return bool(cfg.get("VIGIL_TAPO_USER") and cfg.get("VIGIL_TAPO_PASS"))


def save_camera_account(user, password, path=None):
    """Writes the Tapo camera account into the relay settings, keeping every other line."""
    path = path or ENV_FILE
    try:
        with open(path) as f:
            lines = [l for l in f.read().splitlines()
                     if not l.startswith("VIGIL_TAPO_USER=") and not l.startswith("VIGIL_TAPO_PASS=")]
    except OSError:
        lines = []
    lines += ["VIGIL_TAPO_USER=%s" % user, "VIGIL_TAPO_PASS=%s" % password]
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        f.write("\n".join(lines) + "\n")
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)


def sh(*cmd, timeout=30):
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        return r.returncode, (r.stdout or "") + (r.stderr or "")
    except Exception as e:
        return 1, str(e)


def wired():
    """ETHERNET_V1: a network cable to the router is plugged in and working."""
    rc, out = sh("nmcli", "-t", "-f", "TYPE,STATE", "device")
    return "ethernet:connected" in out


def online():
    rc, out = sh("nmcli", "-t", "-f", "TYPE,STATE", "device")
    if "wifi:connected" not in out and "ethernet:connected" not in out:
        return False
    rc, _ = sh("ping", "-c", "1", "-W", "3", "1.1.1.1", timeout=6)
    return rc == 0


def scan():
    sh("nmcli", "device", "wifi", "rescan", timeout=15)
    time.sleep(3)
    rc, out = sh("nmcli", "-t", "-f", "SSID,SIGNAL,SECURITY", "device", "wifi", "list")
    seen = {}
    for line in out.splitlines():
        parts = line.rsplit(":", 2)
        if len(parts) == 3 and parts[0] and not parts[0].startswith("VIGIL-"):
            name, sig = parts[0].replace("\\:", ":"), int(parts[1] or 0)
            seen[name] = max(sig, seen.get(name, 0))
    return sorted(seen.items(), key=lambda t: -t[1])


def hotspot_on():
    os.makedirs(os.path.dirname(FLAG), exist_ok=True)
    open(FLAG, "w").close()
    # HOTSPOT_24_V1: 2.4 GHz channel 6 is allowed in every country and every phone lists it.
    # Left to itself the box can pick a channel some iPhones never show.
    rc, out = sh("nmcli", "device", "wifi", "hotspot", "ifname", "wlan0", "con-name", "vigil-setup",
                 "ssid", ssid_name(), "password", hotspot_password(), "band", "bg", "channel", "6")
    if rc != 0:
        print("[wifi-setup] hotspot on channel 6 failed (%s); letting the box choose" % out.strip()[:120], flush=True)
        sh("nmcli", "device", "wifi", "hotspot", "ifname", "wlan0", "con-name", "vigil-setup",
           "ssid", ssid_name(), "password", hotspot_password())
    make_visible()


def make_visible():
    """HOTSPOT_VISIBLE_V1: at home the setup Wi-Fi often did not appear in the iPhone's Wi-Fi list
    (it could only be joined by typing its name under Other). The usual causes on a Raspberry Pi:
    the Wi-Fi chip's power saving makes it miss the phone's scans, and NetworkManager may offer
    WPA3 or require protected management frames, which this chip cannot do as a hotspot, so some
    phones hide the network. Plain WPA2 (AES), no power saving, not hidden. If the stricter
    settings do not take, the hotspot as first made stays up."""
    rc, _ = sh("nmcli", "connection", "modify", "vigil-setup",
               "802-11-wireless.hidden", "no", "802-11-wireless.powersave", "2",
               "802-11-wireless-security.key-mgmt", "wpa-psk", "802-11-wireless-security.proto", "rsn",
               "802-11-wireless-security.pairwise", "ccmp", "802-11-wireless-security.group", "ccmp",
               "802-11-wireless-security.pmf", "1")
    if rc == 0:
        rc, out = sh("nmcli", "connection", "up", "vigil-setup", timeout=45)
        if rc != 0:
            print("[wifi-setup] tuned setup Wi-Fi would not start (%s); using the plain one" % out.strip()[:120], flush=True)
            sh("nmcli", "connection", "delete", "vigil-setup")
            sh("nmcli", "device", "wifi", "hotspot", "ifname", "wlan0", "con-name", "vigil-setup",
               "ssid", ssid_name(), "password", hotspot_password(), "band", "bg", "channel", "6")
    sh("iw", "dev", "wlan0", "set", "power_save", "off")


def hotspot_off():
    sh("nmcli", "connection", "down", "vigil-setup")
    sh("nmcli", "connection", "delete", "vigil-setup")
    try:
        os.remove(FLAG)
    except OSError:
        pass


PAGE = """<!doctype html><html><head><meta name=viewport content="width=device-width,initial-scale=1">
<title>VIGIL setup</title><style>
body{font-family:-apple-system,Segoe UI,Roboto,sans-serif;background:#0b0f0d;color:#f2f6f3;margin:0;padding:24px;max-width:480px}
h1{font-size:26px}p{color:#a3b0a9;font-size:17px;line-height:1.5}
select,input,button{width:100%%;font-size:19px;padding:14px;margin:8px 0;border-radius:12px;border:1px solid #2c3a33;box-sizing:border-box}
select,input{background:#141d19;color:#f2f6f3}button{background:#32d74b;color:#000;font-weight:700;border:0}
.msg{background:#3a2a10;color:#ffcf7a;padding:12px;border-radius:10px}</style></head><body>
<h1>Connect VIGIL to Wi-Fi</h1>
<p>Choose the home Wi-Fi and type its password.</p>%s
<form method=post><select name=ssid>%s</select>
<input name=password type=password placeholder="Wi-Fi password" autocomplete=off>
<button>Connect</button></form>
<p>After you tap Connect, this page will stop working. That is normal. Wait 3 minutes:
when the green light on the VIGIL box stays on, it is working.</p></body></html>"""


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _page(self):
        opts = "".join("<option>%s</option>" % html.escape(n) for n, _s in NETWORKS) or "<option>(no networks found)</option>"
        msg = ('<p class=msg>%s</p>' % html.escape(MSG[0])) if MSG[0] else ""
        body = (PAGE % (msg, opts)).encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, code, obj):
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _from_setup_wifi(self):
        """SECURITY_V1: this page answers only phones on the box's own setup Wi-Fi (whose password is
        the setup code), never other devices on the home or facility network."""
        ip = (self.client_address or ("",))[0]
        return ip.startswith("10.42.0.") or ip in ("127.0.0.1", "::1")

    def do_GET(self):
        if not self._from_setup_wifi():
            return self._json(403, {"status": "error", "reason": "join the box's setup Wi-Fi first"})
        if self.path.startswith("/api/"):                       # the VIGIL app is on its setup screen
            NET["setup_used"] = time.time()
        if self.path.startswith("/api/info"):
            cfg = load_env()
            return self._json(200, {"box": "vigil-relay", "camera_id": cfg.get("VIGIL_CAMERA_ID", ""),
                                    "has_camera_account": has_camera_account(cfg),
                                    "camera_mac_known": bool(cfg.get("VIGIL_TAPO_MAC")),
                                    "joining": STATE["joining"], "last_error": STATE["last_error"] or MSG[0],
                                    "known_wifi": known_wifi()})
        if self.path.startswith("/api/networks"):
            return self._json(200, {"networks": [{"ssid": n, "signal": s_} for n, s_ in NETWORKS]})
        self._page()

    def do_POST(self):
        if not self._from_setup_wifi():
            return self._json(403, {"status": "error", "reason": "join the box's setup Wi-Fi first"})
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            n = 0
        NET["setup_used"] = time.time()
        if n < 0 or n > 16384:
            return self._json(413, {"status": "error", "reason": "too large"})
        if self.path.startswith("/api/setup"):
            try:
                body = json.loads(self.rfile.read(n).decode() or "{}")
            except ValueError:
                return self._json(400, {"status": "error", "reason": "bad request"})
            code = "".join(ch for ch in str(body.get("code", "")) if ch.isalnum()).upper()
            if _code() and code != _code():
                return self._json(403, {"status": "error", "reason": "that setup code is not this box's"})
            user, pw = str(body.get("tapo_user") or "").strip(), str(body.get("tapo_pass") or "")
            # SECURITY_V1: one line each in the settings file, nothing that could add another setting
            if any(ch in user + pw for ch in "\r\n\0") or len(user) > 64 or len(pw) > 64:
                return self._json(400, {"status": "error", "reason": "the camera account has characters it cannot use"})
            if user and pw:
                save_camera_account(user, pw)
            elif not has_camera_account():
                return self._json(400, {"status": "error", "reason": "the camera account is missing"})
            ssid = (body.get("ssid") or "").strip()
            if not ssid and not known_wifi():
                return self._json(400, {"status": "error", "reason": "choose the home Wi-Fi"})
            STATE.update(joining=ssid or "(known)", last_error="")
            self._json(200, {"status": "ok", "message": "joining"})
            threading.Thread(target=try_join, args=(ssid, body.get("wifi_password") or ""), daemon=True).start()
            return
        q = parse_qs(self.rfile.read(n).decode())
        ssid = (q.get("ssid") or [""])[0]
        pw = (q.get("password") or [""])[0]
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.end_headers()
        self.wfile.write(b"<meta name=viewport content='width=device-width'><h2>Connecting...</h2>"
                         b"<p>Wait 3 minutes. If the green light stays on, VIGIL is working.</p>")
        threading.Thread(target=try_join, args=(ssid, pw), daemon=True).start()


def known_wifi():
    rc, out = sh("nmcli", "-t", "-f", "NAME,TYPE", "connection", "show")
    return [l.split(":")[0] for l in out.splitlines() if ":802-11-wireless" in l and not l.startswith("vigil-setup:")]


def _wifi_uuids():
    rc, out = sh("nmcli", "-t", "-f", "UUID,TYPE", "connection", "show")
    return {l.split(":")[0] for l in out.splitlines() if ":802-11-wireless" in l}


def try_join(ssid, pw):
    time.sleep(2)
    hotspot_off()
    before = _wifi_uuids()
    if ssid:
        args = ["nmcli", "device", "wifi", "connect", ssid] + (["password", pw] if pw else [])
        rc, out = sh(*args, timeout=60)
    else:
        rc, out = 0, ""
        time.sleep(20)                     # let NetworkManager rejoin a Wi-Fi it already knows
    time.sleep(10)
    if rc == 0 and online():
        MSG[0] = ""
        NET["forced_until"] = 0.0
        STATE.update(joining=None, last_error="", joined=ssid)
        NET["retries_fixed"].discard(ssid)
        keep_retrying()
        print("[wifi-setup] joined %s" % (ssid or "known Wi-Fi"), flush=True)
        return
    print("[wifi-setup] could not join %s: %s" % (ssid, out.strip()[:200]), flush=True)
    if ssid:   # SECURITY_V1: remove only what this try created, never a Wi-Fi saved before
        for u in _wifi_uuids() - before:
            sh("nmcli", "connection", "delete", "uuid", u)
    MSG[0] = ("Could not join %s. Check the Wi-Fi password and try again." % ssid) if ssid else \
        "The box could not get online. Choose the home Wi-Fi."
    STATE.update(joining=None, last_error=MSG[0])
    hotspot_on()


# ALWAYS_ON_V1: the box keeps itself connected with nobody touching it.
#  * NetworkManager retries saved Wi-Fi forever (its default gives up after 4 tries).
#  * While the Wi-Fi itself is down, repairs escalate: reconnect (30 s), restart the
#    radio (2 min), reload the Wi-Fi driver (5 min; the Pi 3 chip can lock up),
#    reboot (10 min, at most once every 20 min so it can never reboot-loop).
#  * If the router answers but the internet is down, there is nothing to fix on
#    the box: it waits, and the cloud's offline alert tells the family.
#  * The setup hotspot opens only when setup is needed: no saved Wi-Fi, no camera
#    account, or the saved Wi-Fi is nowhere to be seen for 10 minutes (moved house).
#    Even then it steps aside every 5 minutes to look for the saved Wi-Fi, unless
#    a phone is connected to it right now.
REBOOT_FILE = os.environ.get("VIGIL_LAST_REBOOT", "/var/lib/vigil-relay/last_reboot")
NET = {"offline_since": None, "level": 0, "hotspot_since": None, "retries_fixed": set(),
       "gone_checked": False, "local_since": None, "forced_until": 0.0, "ever_online": False, "cant_join": False,
       "setup_used": None}
OPEN_SETUP_FLAG = os.environ.get("VIGIL_OPEN_SETUP_FLAG", "/run/vigil-relay/open-setup")
ADD_WIFI_FILE = os.environ.get("VIGIL_ADD_WIFI_FILE", "/run/vigil-relay/add-wifi.json")


def save_wifi(ssid, password):
    """Saves a Wi-Fi on the box (as add_wifi.sh does) without leaving the one it is on."""
    name = "vigil-wifi-" + ssid
    sh("nmcli", "connection", "delete", name)
    cmd = ["nmcli", "connection", "add", "type", "wifi", "ifname", "wlan0", "con-name", name, "ssid", ssid,
           "connection.autoconnect", "yes", "connection.autoconnect-priority", "10",
           "connection.autoconnect-retries", "0", "802-11-wireless.powersave", "2"]
    if password:
        cmd += ["wifi-sec.key-mgmt", "wpa-psk", "wifi-sec.psk", password]
    rc, out = sh(*cmd)
    print("[wifi-setup] saved Wi-Fi %r from the app%s" % (ssid, "" if rc == 0 else ": FAILED " + out.strip()[:80]), flush=True)
    return rc == 0


def take_wifi_from_app():
    """WIFI_FROM_APP_V1: Wi-Fi networks the app sent through VIGIL Cloud while the box was online."""
    try:
        with open(ADD_WIFI_FILE) as f:
            nets = json.load(f)
        os.remove(ADD_WIFI_FILE)
    except (OSError, ValueError):
        return 0
    return sum(1 for n in nets if n.get("ssid") and save_wifi(str(n["ssid"]), str(n.get("password") or "")))


FORCED_S = 15 * 60          # OPEN_SETUP_V1: asked from the app: the setup Wi-Fi stays up this long
PARKED_S = 30 * 60          # PARKED_PHONE_V1: a phone on the setup Wi-Fi that uses nothing for this long is forgotten there
STEP_ASIDE_S = 240          # STAY_CONNECTED_V1: with a saved Wi-Fi, the hotspot looks for it every 4 minutes,
                            # so a box comes back by itself within minutes when the Wi-Fi returns


def default_gateway():
    rc, out = sh("ip", "route", "show", "default")
    w = out.split()
    return w[w.index("via") + 1] if "via" in w else None


def link_state():
    """'internet', 'local' (router answers, internet does not) or 'down'."""
    rc, out = sh("nmcli", "-t", "-f", "TYPE,STATE", "device")
    if "wifi:connected" not in out and "ethernet:connected" not in out:   # ETHERNET_V1
        return "down"
    if sh("ping", "-c", "1", "-W", "3", "1.1.1.1", timeout=6)[0] == 0 or \
            sh("ping", "-c", "1", "-W", "3", "8.8.8.8", timeout=6)[0] == 0:
        return "internet"
    gw = default_gateway()
    if gw and sh("ping", "-c", "1", "-W", "3", gw, timeout=6)[0] == 0:
        return "local"
    return "down"


def keep_retrying():
    """Saved Wi-Fi: retry forever, reconnect on its own, never sleep the radio."""
    for name in known_wifi():
        if name in NET["retries_fixed"]:
            continue
        sh("nmcli", "connection", "modify", name, "connection.autoconnect", "yes",
           "connection.autoconnect-retries", "0", "802-11-wireless.powersave", "2")
        NET["retries_fixed"].add(name)


_DNS = {"checked": 0.0}


def ensure_dns(now):
    """DNS_FIX_V1: a box came back with internet but no name lookup (ping 1.1.1.1 worked,
    github.com did not), so it could not update or report. Every 10 minutes while online, if
    names do not resolve, use 1.1.1.1 and 8.8.8.8 on the Wi-Fi in use (no disconnect)."""
    if now - _DNS["checked"] < 600:
        return None
    _DNS["checked"] = now
    import socket
    try:
        socket.getaddrinfo("github.com", 443)
        return None
    except Exception:
        pass
    rc, out = sh("nmcli", "-t", "-f", "NAME,DEVICE", "connection", "show", "--active")
    name = next((l.split(":")[0] for l in out.splitlines() if l.endswith(":wlan0")), None)
    if name:
        sh("nmcli", "connection", "modify", name, "ipv4.dns", "1.1.1.1 8.8.8.8", "ipv4.ignore-auto-dns", "yes")
        sh("nmcli", "device", "reapply", "wlan0")
    print("[net] name lookup was broken; using 1.1.1.1 and 8.8.8.8", flush=True)
    return "dns fixed"


# STRONGER_WIFI_V1: a home with several Wi-Fi points (a mesh, an extender) gives them all one name, and a box
# can hold on to the far one it joined first (home02 sat at -81 dBm). Only when the signal has been weak for
# two minutes does it look; it moves only to the same Wi-Fi, clearly stronger, and at most once in 6 hours.
WEAK_DBM = -75
STRONGER_DB = 12
_ROAM = {"seen": [], "look_at": 0.0, "wait": 1800}


def link_now():
    """(network name, access point, dBm) of the Wi-Fi in use, or None."""
    rc, out = sh("iw", "dev", "wlan0", "link", timeout=6)
    m = re.search(r"Connected to ([0-9a-f:]{17})", out)
    ssid, sig = re.search(r"SSID: (.+)", out), re.search(r"signal: (-?\d+)", out)
    return (ssid.group(1).strip(), m.group(1), int(sig.group(1))) if rc == 0 and m and ssid and sig else None


def access_points(ssid):
    """[(dBm, access point)] of this same network, strongest first."""
    rc, out = sh("iw", "dev", "wlan0", "scan", timeout=20)
    found, cur = [], None
    for line in out.splitlines():
        m = re.match(r"BSS ([0-9a-f:]{17})", line)
        t = line.strip()
        if m:
            cur = [None, m.group(1)]
        elif cur and t.startswith("signal:"):
            cur[0] = int(float(t.split()[1]))
        elif cur and t.startswith("SSID:") and t[5:].strip() == ssid and cur[0] is not None:
            found.append((cur[0], cur[1]))
    return sorted(found, reverse=True)


def stronger_wifi(now):
    here = link_now()
    if not here or wired():
        _ROAM["seen"] = []
        return None
    ssid, bssid, dbm = here
    _ROAM["seen"] = (_ROAM["seen"] + [dbm])[-8:]
    usual = sorted(_ROAM["seen"])[len(_ROAM["seen"]) // 2]
    if len(_ROAM["seen"]) < 8 or usual >= WEAK_DBM or now < _ROAM["look_at"]:
        return None
    best = next(((s_, b) for s_, b in access_points(ssid) if b != bssid), None)
    if not best or best[0] < usual + STRONGER_DB:
        _ROAM["look_at"] = now + _ROAM["wait"]          # nothing better: look less and less often
        _ROAM["wait"] = min(6 * 3600, _ROAM["wait"] * 2)
        return None
    rc, out = sh("nmcli", "-t", "-f", "NAME,DEVICE", "connection", "show", "--active")
    name = next((l.rsplit(":", 1)[0].replace("\\:", ":") for l in out.splitlines() if l.endswith(":wlan0")), None)
    if not name:
        return None
    _ROAM.update(seen=[], look_at=now + 6 * 3600, wait=1800)
    print("[net] weak Wi-Fi (%d dBm); moving to a closer access point (%d dBm)" % (usual, best[0]), flush=True)
    rc, out = sh("nmcli", "connection", "up", name, "ap", best[1], timeout=45)
    if rc != 0:                                          # never left without: back to whichever answers
        sh("nmcli", "device", "connect", "wlan0", timeout=45)
        return "stayed"
    return "moved"


def saved_ssid(name):
    """SAVED_SSID_V1: a saved Wi-Fi's real network name. The saved entry's own name often differs
    (Raspberry Pi Imager calls it "preconfigured", NetworkManager adds " 1" to repeats), and
    comparing that to the names in a scan said "not in range" while it was."""
    rc, out = sh("nmcli", "-g", "802-11-wireless.ssid", "connection", "show", name)
    out = out.strip()
    return out if rc == 0 and out else name


def saved_visible():
    """Is any saved Wi-Fi in range? (A scan is not possible while the hotspot is up.)"""
    seen = {n for n, _s in scan()}
    return any(k in seen or saved_ssid(k) in seen for k in known_wifi())


def hotspot_clients():
    rc, out = sh("iw", "dev", "wlan0", "station", "dump")
    return out.count("Station ")


def may_reboot(now):
    try:
        with open(REBOOT_FILE) as f:
            last = float(f.read().strip() or 0)
    except (OSError, ValueError):
        last = 0.0
    return now - last >= 20 * 60


def do_reboot(now, why):
    try:
        os.makedirs(os.path.dirname(REBOOT_FILE), exist_ok=True)
        with open(REBOOT_FILE, "w") as f:
            f.write(str(now))
    except OSError:
        pass
    print("[net] %s; restarting the box" % why, flush=True)
    sh("systemctl", "reboot")


def hotspot_active():
    rc, out = sh("nmcli", "-t", "-f", "NAME", "connection", "show", "--active")
    return rc != 0 or "vigil-setup" in out.split()     # if nmcli itself fails, do not churn


def open_setup(why):
    NETWORKS[:] = scan()
    print("[wifi-setup] %s; opening %s" % (why, ssid_name()), flush=True)
    hotspot_on()
    NET["hotspot_since"] = time.time()


def tick(now=None):
    """One check, every 15 s. Returns what it did (for the log and the tests)."""
    now = now or time.time()
    if STATE["joining"]:
        return "joining"
    take_wifi_from_app()
    ready = has_camera_account()
    saved = known_wifi()
    # OPEN_SETUP_V1: the owner tapped "Change Wi-Fi" or "Set up a new camera" in the VIGIL app
    if os.path.exists(OPEN_SETUP_FLAG):
        try:
            os.remove(OPEN_SETUP_FLAG)
        except OSError:
            pass
        NET["forced_until"] = now + FORCED_S
        if not os.path.exists(FLAG):
            open_setup("asked from the VIGIL app")
            return "setup: asked from the app"
    if os.path.exists(FLAG) and not hotspot_active():           # HOTSPOT_CHECK_V1: it failed or was dropped: open it again
        print("[wifi-setup] setup Wi-Fi is not actually on; opening it again", flush=True)
        os.remove(FLAG)
        if not (ready and saved) and not (saved and link_state() == "internet"):
            open_setup("setup Wi-Fi was down")
            return "hotspot reopened"
        NET.update(hotspot_since=None)
    if os.path.exists(FLAG):                                    # hotspot is up
        if now < NET["forced_until"]:
            return "hotspot"                                    # asked from the app: stay up for the person
        # ONLINE_FIRST_V1: step aside even without a camera account, so the box can get online,
        # update itself and be reached from home; the app opens setup again when it needs it.
        if (saved or wired()) and now - (NET["hotspot_since"] or now) >= STEP_ASIDE_S and \
                (not hotspot_clients() or now - max(NET["hotspot_since"] or now, NET.get("setup_used") or 0) >= PARKED_S):
            hotspot_off()                                       # step aside and look for the saved Wi-Fi
            # check again 20 s from now (not 60): if the saved Wi-Fi is still not there, the setup
            # Wi-Fi is back almost at once for anyone trying to join it
            NET.update(hotspot_since=None, offline_since=now - 40, level=0, gone_checked=False)
            return "left hotspot to look for saved Wi-Fi"
        return "hotspot"
    if not saved and ready and wired():
        return link_state()                                     # ETHERNET_V1: on a cable, no Wi-Fi needed
    if not saved:
        open_setup("no Wi-Fi saved")
        return "setup: no wifi"
    keep_retrying()
    st = link_state()
    if not ready:
        # ONLINE_FIRST_V1: a box that is online but has no camera account yet used to drop its
        # Wi-Fi at once for its setup Wi-Fi, so it never updated and nobody could reach it. Now it
        # stays online (updates, Tailscale, the cloud sees "needs camera account"), and the VIGIL
        # app asks it, through the cloud, to open its setup Wi-Fi when the family sets the camera up.
        if st == "internet":
            NET.update(offline_since=None, level=0, gone_checked=False, local_since=None, ever_online=True)
            ensure_dns(now)
            return "internet (no camera account yet)"
        open_setup("no camera account yet")
        return "setup: no camera account"
    if st in ("internet", "local"):
        if NET["offline_since"] and st == "internet":
            print("[net] back online after %.0f s" % (now - NET["offline_since"]), flush=True)
        if st == "internet":
            NET.update(offline_since=None, level=0, gone_checked=False, local_since=None, ever_online=True, cant_join=False)
            ensure_dns(now)
            return "moved to a closer access point" if stronger_wifi(now) == "moved" else st
        # "local": on a Wi-Fi whose internet is down. Usually the router's problem, so wait. But if this
        # box has never been online since it started (just set up on the wrong network, or a guest
        # Wi-Fi with a sign-in page), offer setup after 15 minutes.
        NET["local_since"] = NET["local_since"] or now
        if not NET["ever_online"] and now - NET["local_since"] >= 900:
            NET["local_since"] = None
            open_setup("on Wi-Fi but no internet for 15 minutes")
            return "setup: no internet"
        return st
    if NET["offline_since"] is None:
        NET["offline_since"] = now
    dur = now - NET["offline_since"]
    lv = NET["level"]
    # FAST_SETUP_V1: a box set up somewhere else (another house, another country) should not make the
    # family wait 10 minutes. After 1 minute offline, if none of its saved Wi-Fi is in range at all,
    # open the setup Wi-Fi straight away. (If a saved Wi-Fi IS in range, the repairs below run.)
    if dur >= 60 and not NET["gone_checked"]:
        NET["gone_checked"] = True
        if not saved_visible():
            open_setup("none of the saved Wi-Fi is in range")
            return "setup: saved wifi not in range"
    # STAY_CONNECTED_V1: it already found that the saved Wi-Fi will not let it in (the password was
    # changed): after a short try, put the setup Wi-Fi back at once so the family can give the new one
    if NET.get("cant_join") and dur >= 90:
        open_setup("the saved Wi-Fi still will not let the box join")
        return "setup: still cannot join"
    if dur >= 600 and lv < 4:
        NET["level"] = 4
        if not saved_visible():
            open_setup("saved Wi-Fi not seen for 10 minutes")
            return "setup: saved wifi gone"
        if may_reboot(now):
            do_reboot(now, "Wi-Fi down for 10 minutes")
            return "reboot"
        # STAY_CONNECTED_V1: in range, repaired, rebooted, and still not in: the Wi-Fi's password was
        # most likely changed. Before, the box kept repairing forever and nobody could reach it.
        NET["cant_join"] = True
        open_setup("the saved Wi-Fi is in range but will not let the box join (password changed?)")
        return "setup: cannot join saved wifi"
    if dur >= 300 and lv < 3:
        NET["level"] = 3
        print("[net] reloading the Wi-Fi driver", flush=True)
        sh("modprobe", "-r", "brcmfmac")
        time.sleep(2)
        sh("modprobe", "brcmfmac")
        return "driver reloaded"
    if dur >= 120 and lv < 2:
        NET["level"] = 2
        print("[net] restarting the Wi-Fi radio", flush=True)
        sh("nmcli", "radio", "wifi", "off")
        time.sleep(3)
        sh("nmcli", "radio", "wifi", "on")
        return "radio restarted"
    if dur >= 30 and lv < 1:
        NET["level"] = 1
        print("[net] Wi-Fi down; reconnecting", flush=True)
        sh("nmcli", "device", "connect", "wlan0", timeout=45)
        return "reconnect"
    return "down"


def main():
    time.sleep(int(os.environ.get("VIGIL_WIFI_WAIT_S", "60")))
    srv = ThreadingHTTPServer(("0.0.0.0", 80), H)
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    while True:
        try:
            tick()
        except Exception as e:
            print("[net] check error: %s" % e, flush=True)
        time.sleep(15)


if __name__ == "__main__":
    main()
