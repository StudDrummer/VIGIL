#!/usr/bin/env python3
"""
vigilctl: manage the VIGIL cloud (cameras, people's accounts, who sees what).

Run on the cloud server, from the cloud/ folder:

  python3 vigilctl.py init --domain api.vigilhealth.me
  python3 vigilctl.py add-camera --name "Rushil home - living room" --home "Rushil home" --tz America/Los_Angeles
  python3 vigilctl.py cameras
  python3 vigilctl.py camera-url home01           # setup code and relay settings again
  python3 vigilctl.py card home01 --tapo-user vigil --tapo-pass ... --app-link ... --contact ...   # printable card
  python3 vigilctl.py add-user --email mom@example.com --name "Mom"
  python3 vigilctl.py grant --email mom@example.com --camera home01
  python3 vigilctl.py reset-password --email mom@example.com
  python3 vigilctl.py remove-camera home01        # stops it; its data folder is kept
  python3 vigilctl.py lost-box home02             # stolen or missing box: everything on it stops working
  python3 vigilctl.py reset-box home02            # the same box with a new memory card
  python3 vigilctl.py release home02              # its card works once more, for a new family
  python3 vigilctl.py apply                       # rewrite configs and (re)start everything

Every change rewrites three generated files and applies them:
  config/sites.json      what the gateway knows about each camera
  config/mediamtx.yml    which camera may send video to which path
  docker-compose.yml     one container per camera, plus the shared services
"""
import argparse
import hashlib
import json
import os
import re
import secrets
import sqlite3
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
CONF = os.path.join(HERE, "config")
STATE = os.path.join(CONF, "vigil_cloud.json")      # the source of truth (secret: keep private)
DATA = os.path.join(HERE, "data")


def load():
    if not os.path.exists(STATE):
        sys.exit("Not initialised. Run: python3 vigilctl.py init --domain <your domain>")
    with open(STATE) as f:
        return json.load(f)


def save(st):
    os.makedirs(CONF, exist_ok=True)
    tmp = STATE + ".tmp"
    with open(tmp, "w") as f:
        json.dump(st, f, indent=2)
    os.chmod(tmp, 0o600)
    os.replace(tmp, STATE)


CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"     # no 0/O or 1/I mix-ups


def new_setup_code(st):
    used = {c.get("setup_code") for c in st.get("cameras", [])}
    while True:
        raw = "".join(secrets.choice(CODE_ALPHABET) for _ in range(8))
        code = raw[:4] + "-" + raw[4:]
        if code not in used:
            return code


def migrate(st):
    """Older cameras get a setup code and an SRT passphrase."""
    changed = False
    for c in st.get("cameras", []):
        if not c.get("setup_code"):
            c["setup_code"] = new_setup_code(st); changed = True
        if not c.get("srt_passphrase"):
            c["srt_passphrase"] = secrets.token_hex(16); changed = True
        if not c.get("reader_pass"):       # OWN_VIDEO_ONLY_V1: this camera's server may read this camera only
            c["reader_pass"] = secrets.token_urlsafe(18); changed = True
        if not c.get("sensor_key"):        # SENSOR_KEY_V1: a room sensor never holds the box's or the video's key
            c["sensor_key"] = secrets.token_urlsafe(24); changed = True
    return changed


def render(st):
    """Write the three generated files from the state."""
    if migrate(st):
        save(st)
    cams = [c for c in st["cameras"] if not c.get("removed")]
    # gateway
    sites = [{"id": c["id"], "name": c["name"], "home": c.get("home", ""), "room": c.get("room", ""),
              "timezone": c.get("tz", ""), "ntfy_topic": c["ntfy_topic"], "api_key": c["api_key"],
              "setup_code": c.get("setup_code", ""),
              # SETUP_LIVE_V1: the relay box reports its setup progress with its stream password
              "relay_key_sha256": hashlib.sha256(c["stream_pass"].encode()).hexdigest(),
              "sensor_key_sha256": hashlib.sha256(c["sensor_key"].encode()).hexdigest(),       # SENSOR_KEY_V1
              # REMOTE_SITE_V1: a camera whose server runs elsewhere (the home Jetson, over Tailscale)
              "internal_url": c.get("remote_url") or "http://site-%s:5001" % c["id"]} for c in cams]
    for site, c in zip(sites, cams):
        if c.get("remote_url"):
            site["api_key"] = c["remote_key"]
            site["remote"] = True
        elif c.get("pull_url"):
            site["no_box"] = True              # SETUP_NOBOX_V1: the cloud fetches the video, no box involved
        else:
            # MULTI_CAM_V1: what a box needs to send this camera's video. The gateway hands it only to a
            # box that proved its own key and that this camera's owner chose; never to an app.
            site["stream"] = {"stream_user": c["stream_user"], "stream_pass": c["stream_pass"],
                              "srt_passphrase": c["srt_passphrase"], "rtmp": camera_url(st, c)}
    _write(os.path.join(CONF, "sites.json"), json.dumps({"sites": sites}, indent=2), secret=True)

    # mediamtx: each camera may publish only to its own path; sites may only read.
    users = ["  - user: %s\n    pass: %s\n    ips: []\n    permissions:\n      - action: publish\n        path: %s\n"
             % (c["stream_user"], c["stream_pass"], c["id"]) for c in cams]
    # OWN_VIDEO_ONLY_V1: one shared reader could read every home's video, so a break-in at one camera's server
    # (which is fed by that home's box) would have opened them all. Now each server has a login for its own path.
    users += ["  - user: reader_%s\n    pass: %s\n    ips: []\n    permissions:\n      - action: read\n        path: %s\n"
              % (c["id"], c["reader_pass"], c["id"]) for c in cams if not c.get("remote_url")]
    paths = []
    for c in cams:
        if c.get("remote_url"):
            continue                       # REMOTE_SITE_V1: no video comes through the cloud
        if c.get("pull_url"):
            paths.append("  %s:\n    source: %s\n    sourceOnDemand: no\n" % (c["id"], c["pull_url"]))
        else:
            # SRT_V1: video from a VIGIL relay box arrives encrypted with this camera's own passphrase.
            paths.append("  %s:\n    srtPublishPassphrase: %s\n" % (c["id"], c["srt_passphrase"]))
    mtx = ("# Generated by vigilctl.py. Do not edit by hand.\n"
           "logLevel: info\n"
           "authMethod: internal\n"
           "authInternalUsers:\n" + "".join(users) +
           "rtmp: yes\nrtmpAddress: :1935\n"
           "rtsp: yes\nrtspAddress: :8554\nrtspTransports: [tcp]\n"
           "srt: yes\nsrtAddress: :8890\n"
           "hls: no\nwebrtc: no\napi: no\nmetrics: no\nplayback: no\n"
           "pathDefaults:\n  record: no\n"
           "paths:\n" + ("".join(paths) if paths else "  {}\n"))
    _write(os.path.join(CONF, "mediamtx.yml"), mtx, secret=True)

    # docker compose
    svc = []
    for c in cams:
        if c.get("remote_url"):
            continue                       # REMOTE_SITE_V1: its server runs elsewhere
        svc.append("""
  site-{id}:
    image: vigil-site:latest
    restart: unless-stopped
    environment:
      VIGIL_API_KEY: "{api_key}"
      VIGIL_RTSP_URL: "rtsp://reader_{id}:{reader}@mediamtx:8554/{id}"
      VIGIL_ROOM_ID: "room_1"
      VIGIL_NTFY_TOPIC: "{topic}"
      VIGIL_PUSH_LABEL: "{label}"
      VIGIL_LOCAL_WATCHDOG: "0"
      VIGIL_BED_EXIT_ALWAYS: "{bed_always}"
      VIGIL_FLOOR_ALERT_S: "{floor_s}"
      VIGIL_FACE_ID: "{face}"
      PYTHONFAULTHANDLER: "1"
      VIGIL_PUSH_URL: "http://gateway:8080/internal/push/{id}"
      VIGIL_CPU_MODE: "1"
      VIGIL_FALL_V5: "{fall_v5}"
      OMP_NUM_THREADS: "{threads}"
      MKL_NUM_THREADS: "{threads}"
      # RTSP_TCP_V1: mediamtx serves the camera inside the server over TCP only; without
      # this OpenCV asks for UDP first (461), stalls 30 s per try, and then crashes.
      OPENCV_FFMPEG_CAPTURE_OPTIONS: "rtsp_transport;tcp|stimeout;10000000"
      TZ: "{tz}"
      HOME: /root
    volumes:
      - ./data/sites/{id}:/root/passive-health-moniter
    shm_size: "256m"
    cpus: {cpus}
    mem_limit: 3g
    # OWN_VIDEO_ONLY_V1: a break-in through a hostile video stream finds no extra rights to climb with
    security_opt: ["no-new-privileges:true"]
    cap_drop: [NET_RAW, MKNOD, SETFCAP, SETPCAP, SYS_CHROOT, AUDIT_WRITE]
    depends_on: [mediamtx]
    networks: [vigil]
""".format(id=c["id"], api_key=c["api_key"], reader=c["reader_pass"], topic=c["ntfy_topic"],
           tz=c.get("tz") or "UTC", cpus=st.get("cpus_per_camera", 2),
           threads=max(1, int(float(st.get("cpus_per_camera", 2)))),
           # FALL_V5_CLOUD_V1: on unless a home turns it off. 160 public clips of four other people (tools: see HANDOVER)
           # showed 11 to 14 more of 68 falls caught with these rules, also at a cloud camera's 2 to 5 pictures a second.
           fall_v5="1" if c.get("fall_v5", st.get("fall_v5", True)) else "0",
           label=(c.get("room") or "").replace('"', ''), bed_always="1" if c.get("bed_exit_always") else "0",
           floor_s=int(c.get("floor_alert_s", 60)), face="1" if c.get("face_id", True) else "0"))
    compose = """# Generated by vigilctl.py. Do not edit by hand.
services:
  caddy:
    image: caddy:2
    restart: unless-stopped
    ports: ["80:80", "443:443"]
    volumes:
      - ./Caddyfile:/etc/caddy/Caddyfile:ro
      - ./data/caddy:/data
    networks: [vigil]

  gateway:
    build: ./gateway
    image: vigil-gateway:latest
    restart: unless-stopped
    environment:
      VIGIL_CONFIG: /config
      VIGIL_DATA: /data
    env_file:
      - ./config/email.env
    volumes:
      - ./config:/config:ro
      - ./data/gateway:/data
    networks: [vigil]

  mediamtx:
    image: bluenviron/mediamtx:1
    restart: unless-stopped
    ports: ["1935:1935", "8890:8890/udp"]
    volumes:
      - ./config/mediamtx.yml:/mediamtx.yml:ro
    networks: [vigil]
""" + "".join(svc) + """
networks:
  vigil: {}
"""
    _write(os.path.join(HERE, "docker-compose.yml"), compose, secret=True)
    _write(os.path.join(HERE, "Caddyfile"),
           "%s {\n  encode gzip\n  reverse_proxy gateway:8080 {\n    flush_interval -1\n  }\n}\n" % st["domain"])
    for c in cams:
        os.makedirs(os.path.join(DATA, "sites", c["id"]), exist_ok=True)
    ep = os.path.join(CONF, "email.env")
    if not os.path.exists(ep):
        _write(ep, "# ALERT_EMAIL_V1: fill these in to send alert, welcome and password emails.\n"
                   "# Example for Google Workspace / Gmail with an app password:\n"
                   "#   VIGIL_SMTP_HOST=smtp.gmail.com\n#   VIGIL_SMTP_PORT=587\n"
                   "VIGIL_SMTP_HOST=\nVIGIL_SMTP_PORT=587\nVIGIL_SMTP_USER=\nVIGIL_SMTP_PASSWORD=\n"
                   "VIGIL_SMTP_FROM=VIGIL <alerts@vigilhealth.me>\n", secret=True)


def _write(path, text, secret=False):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        f.write(text)
    if secret:
        os.chmod(path, 0o600)


def compose_up(st, quiet=False):
    if os.environ.get("VIGILCTL_NO_DOCKER") == "1":
        return
    cmd = ["docker", "compose", "up", "-d", "--remove-orphans"]
    if not quiet:
        print("$ " + " ".join(cmd))
    subprocess.run(cmd, cwd=HERE, check=False)
    # MTX_RELOAD_V1: mediamtx does not always notice its settings file changing
    # through the container mount, so a new camera's path stayed "not configured".
    subprocess.run(["docker", "compose", "restart", "mediamtx"], cwd=HERE, check=False,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def gw_db():
    os.makedirs(os.path.join(DATA, "gateway"), exist_ok=True)
    path = os.path.join(DATA, "gateway", "gateway.db")
    sys.path.insert(0, os.path.join(HERE, "gateway"))
    os.environ.setdefault("VIGIL_WATCHDOG", "0")
    os.environ["VIGIL_DATA"] = os.path.join(DATA, "gateway")
    os.environ["VIGIL_CONFIG"] = CONF
    import gateway  # noqa: F401  creates the tables
    return sqlite3.connect(path)


def relay_config(st, c):
    """SRT_V1: the settings file for this camera's VIGIL relay box."""
    return ("# VIGIL relay settings for camera %s (%s). Keep private.\n"
            "VIGIL_CAMERA_ID=%s\nVIGIL_CLOUD_HOST=%s\nVIGIL_SRT_PORT=8890\n"
            "VIGIL_STREAM_USER=%s\nVIGIL_STREAM_PASS=%s\nVIGIL_SRT_PASSPHRASE=%s\n"
            "VIGIL_RTMP_FALLBACK=%s\nVIGIL_SETUP_CODE=%s\n" % (c["id"], c["name"], c["id"], st["domain"], c["stream_user"],
                                           c["stream_pass"], c["srt_passphrase"], camera_url(st, c),
                                           c.get("setup_code", "")))


def camera_url(st, c):
    return "rtmp://%s:1935/%s?user=%s&pass=%s" % (st["domain"], c["id"], c["stream_user"], c["stream_pass"])


# ---------------------------------------------------------------- commands
def cmd_init(a):
    if os.path.exists(STATE):
        sys.exit("Already initialised (%s)." % STATE)
    st = {"domain": a.domain, "reader_pass": secrets.token_urlsafe(18), "cameras": [],
          "cpus_per_camera": a.cpus}
    save(st)
    render(st)
    print("Initialised for %s. Next: point a DNS A record for %s at this server's IP, then add a camera."
          % (a.domain, a.domain))


def cmd_add_camera(a):
    st = load()
    n = len(st["cameras"]) + 1
    cid = a.id or "home%02d" % n
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{1,30}", cid) or any(c["id"] == cid for c in st["cameras"]):
        sys.exit("Camera id must be new, lowercase letters/digits/dashes: %s" % cid)
    c = {"id": cid, "name": a.name, "home": a.home or a.name, "room": a.room or "", "tz": a.tz,
         "api_key": secrets.token_urlsafe(32), "stream_user": "cam_" + cid.replace("-", "_"),
         "stream_pass": secrets.token_urlsafe(18), "ntfy_topic": "vigil-" + secrets.token_hex(12),
         "setup_code": new_setup_code(st), "srt_passphrase": secrets.token_hex(16),
         "pull_url": a.pull_url or "", "bed_exit_always": bool(a.hospital), "floor_alert_s": a.floor_alert_s,
         "face_id": not a.no_face}
    st["cameras"].append(c)
    save(st)
    render(st)
    compose_up(st)
    rp = os.path.join(CONF, "relay_%s.env" % cid)
    _write(rp, relay_config(st, c), secret=True)
    print("\nCamera '%s' added as %s." % (a.name, cid))
    print("SETUP CODE (print on the card; the family types it in the app):  %s" % c["setup_code"])
    print("Relay box settings file: %s" % rp)
    if c["pull_url"]:
        print("The cloud will pull its video from the address you gave.")
    else:
        print("With a VIGIL relay box: copy the settings file above onto it and run relay/install.sh.")
        print("A camera that can send RTMP by itself instead: Network > RTMP > Custom address:\n  %s" % camera_url(st, c))
    print("Caregivers get alerts by subscribing to this topic in the ntfy app:\n  %s" % c["ntfy_topic"])


def cmd_cameras(_a):
    st = load()
    for c in st["cameras"]:
        print("%-10s %-38s %-26s %s%s" % (c["id"], c["name"], c.get("home", ""), c.get("tz", ""),
                                         "  (removed)" if c.get("removed") else ""))


CARD_HTML = """<!doctype html><html><head><meta charset="utf-8"><title>VIGIL setup card</title>
<style>
@page{size:A5;margin:12mm}
body{font-family:-apple-system,"Segoe UI",Roboto,Arial,sans-serif;color:#111;margin:0;font-size:14px;line-height:1.45}
.top{display:flex;gap:22px;align-items:center}
h1{font-size:30px;margin:0;letter-spacing:-.5px}
.sub{color:#555;margin:2px 0 0}
#qr{width:150px;height:150px;flex:none}
#qr img,#qr canvas{width:150px!important;height:150px!important}
.code{font-size:30px;font-weight:800;letter-spacing:5px;border:2.5px solid #111;border-radius:10px;padding:6px 14px;display:inline-block;margin:8px 0 2px}
ol{padding-left:22px;margin:14px 0}li{margin:7px 0}
table{border-collapse:collapse;width:100%%;margin-top:6px}td{border-top:1px solid #ddd;padding:5px 4px;vertical-align:top}
.small{color:#555;font-size:12px}
.sticker{border:1.5px dashed #111;border-radius:8px;padding:8px 12px;font-size:15px;margin-top:10px;display:inline-flex;gap:12px;align-items:center}
#wqr{width:72px;height:72px;flex:none}#wqr img,#wqr canvas{width:72px!important;height:72px!important}
</style>
<script src="https://cdnjs.cloudflare.com/ajax/libs/qrcodejs/1.0.0/qrcode.min.js"></script>
</head><body>
<div class="top">
  <div id="qr"></div>
  <div><h1>VIGIL</h1><p class="sub">%(name)s &middot; box <b>VIGIL-%(id)s</b></p>
  <div class="code">%(code)s</div>
  <div class="small">Point your iPhone camera at the square to start.<br>It works once, for the person who sets VIGIL up. They invite the rest of the family in the app.</div></div>
</div>
<ol>
<li>Plug the <b>VIGIL box</b> in near your Wi-Fi router, and the <b>camera</b> where it will watch.</li>
<li>Install VIGIL: %(app_link)s</li>
<li>Scan the square with the iPhone camera, or open VIGIL and type the code. The app guides you through everything else, in about 10 minutes.</li>
</ol>
<table>
<tr><td><b>Light steady</b></td><td>Working.</td></tr>
<tr><td><b>Two blinks, pause</b></td><td>Ready to set up, or needs Wi-Fi: open VIGIL.</td></tr>
<tr><td><b>Slow blink</b></td><td>Cannot find the camera: check it is plugged in and on the same Wi-Fi.</td></tr>
<tr><td><b>Fast blink</b></td><td>No internet: check the home Wi-Fi.</td></tr>
</table>
<div class="sticker"><div id="wqr"></div><div>VIGIL box &middot; <b>%(name)s</b><br>Wi-Fi VIGIL-%(id)s &middot; code %(code)s</div></div>
<p class="small">Cut out the line above and stick it on the box, so it is clear which camera it belongs to.
If the app cannot reach the box, point the iPhone camera at the small square and tap Join: it joins the box's
setup Wi-Fi (shown while the light blinks twice, then pauses) without typing anything.</p>
<p class="small">Power cuts are fine: everything starts again by itself. Help: %(help)s<br>
VIGIL is a safety and wellness tool, not a medical device. No sound is used and no video is recorded.</p>
<script>new QRCode(document.getElementById("qr"),{text:"https://vigilhealth.me/setup.html#code=%(code_raw)s",width:300,height:300,correctLevel:QRCode.CorrectLevel.M});
new QRCode(document.getElementById("wqr"),{text:"WIFI:T:WPA;S:VIGIL-%(id)s;P:%(code_raw)s;;",width:200,height:200,correctLevel:QRCode.CorrectLevel.M});</script>
</body></html>"""


def cmd_card(a):
    """A printable setup card for the family, with this camera's code filled in."""
    import html as _h
    st = load()
    c = next((c for c in st["cameras"] if c["id"] == a.camera), None)
    if not c:
        sys.exit("No camera %s" % a.camera)
    migrate(st) and save(st)
    esc = lambda v: _h.escape(v or "")
    out = os.path.join(CONF, "card_%s.html" % c["id"])
    _write(out, CARD_HTML % {
        "name": esc(c["name"]), "code": esc(c["setup_code"]), "id": esc(c["id"]),
        "code_raw": esc("".join(ch for ch in c["setup_code"] if ch.isalnum())),
        "app_link": esc(a.app_link) or "the link VIGIL sent you",
        "help": esc(a.help) or "contact the person who gave you VIGIL"}, secret=True)
    print("Setup card: %s  (open it in a browser and print)" % out)


def cmd_camera_url(a):
    st = load()
    c = next((c for c in st["cameras"] if c["id"] == a.camera), None)
    if not c:
        sys.exit("No camera %s" % a.camera)
    migrate(st) and save(st)
    print("Setup code: %s" % c["setup_code"])
    print(camera_url(st, c))
    print("ntfy topic: %s" % c["ntfy_topic"])
    rp = os.path.join(CONF, "relay_%s.env" % c["id"])
    _write(rp, relay_config(st, c), secret=True)
    print("Relay box settings file: %s" % rp)


def cmd_edit_camera(a):
    st = load()
    c = next((c for c in st["cameras"] if c["id"] == a.camera), None)
    if not c:
        sys.exit("No camera %s" % a.camera)
    for k in ("name", "home", "room", "tz", "pull_url", "floor_alert_s"):
        v = getattr(a, k)
        if v is not None:
            c[k] = v
    if a.hospital is not None:
        c["bed_exit_always"] = a.hospital == "on"
    if a.face is not None:
        c["face_id"] = a.face == "on"
    if getattr(a, "new_falls", None) is not None:
        c["fall_v5"] = a.new_falls == "on"
    save(st)
    render(st)
    compose_up(st)
    print("Updated %s." % a.camera)


def cmd_remove_camera(a):
    st = load()
    for c in st["cameras"]:
        if c["id"] == a.camera:
            c["removed"] = True
    save(st)
    render(st)
    compose_up(st)
    print("Stopped %s. Its data stays in data/sites/%s until you delete it." % (a.camera, a.camera))


def _forget_box_key(db, cid):
    db.execute("DELETE FROM site_prefs WHERE site_id=? AND key='box_key'", (cid,))


def cmd_reset_box(a):
    """BOX_KEY_V1: a new memory card (or a replacement box with the same settings) makes a new key. Forget the
    old one, so the next box that reports with this camera's settings is the one that counts."""
    st = load()
    if not any(c["id"] == a.camera for c in st["cameras"]):
        sys.exit("No camera %s" % a.camera)
    db = gw_db()
    _forget_box_key(db, a.camera)
    db.commit()
    print("VIGIL-%s: the next box that reports is the one VIGIL trusts. If the old box is lost, use lost-box instead." % a.camera)


def cmd_lost_box(a):
    """LOST_BOX_V1: a stolen or missing box. Whoever holds it can read everything on its memory card, so everything
    on that card stops working: its stream key, encryption key, setup code and own key, and the stream keys of
    any other camera it carried. The family's accounts, history and alerts are not touched."""
    st = load()
    c = next((c for c in st["cameras"] if c["id"] == a.camera and not c.get("removed")), None)
    if not c or c.get("remote_url"):
        sys.exit("No box %s" % a.camera)
    db = gw_db()
    carried = [r[0] for r in db.execute("SELECT site_id FROM site_prefs WHERE key='box_of' AND value=?", (c["id"],))]
    also = [x for x in st["cameras"] if x["id"] in carried and not x.get("removed")]
    if not a.yes:
        print("This cuts off VIGIL-%s%s. Falls there are not detected until a box is set up again." % (
            c["id"], (", which also carries " + ", ".join(x["id"] for x in also)) if also else ""))
        if input("Type the camera's id to go on: ").strip() != c["id"]:
            sys.exit("Nothing was changed.")
    migrate(st)
    for x in [c] + also:
        x["stream_pass"] = secrets.token_urlsafe(18)
        x["srt_passphrase"] = secrets.token_hex(16)
    c["setup_code"] = new_setup_code(st)
    save(st)                                             # first: nothing after this can bring the old keys back
    render(st)
    for x in [c] + also:
        _forget_box_key(db, x["id"])
    db.execute("UPDATE site_prefs SET value='' WHERE key='box_of' AND (value=? OR site_id=?)", (c["id"], c["id"]))
    db.commit()
    compose_up(st)
    print("\nVIGIL-%s is cut off: nothing on that box works with VIGIL any more." % c["id"])
    for x in [c] + also:
        rp = os.path.join(CONF, "relay_%s.env" % x["id"])
        _write(rp, relay_config(st, x), secret=True)
        print("New settings for %s's box: %s" % (x["id"], rp))
    print("New setup code for %s: %s   (print a new card: python3 vigilctl.py card %s)" % (c["id"], c["setup_code"], c["id"]))
    print("\nStill to do by hand, because these were on the card too:")
    print("  1. Tailscale: login.tailscale.com, Machines, remove vigil-relay-%s (home01 and home02 are called vigil-%s)." % (c["id"], c["id"]))
    print("  2. The home's Wi-Fi: the family changes its password.")
    print("  3. The camera%s: Tapo app, camera, Settings, Advanced settings, Camera account: a new password" % ("s" if also else ""))
    print("     (for %s, the new setup code above, capitals, no dash)." % c["id"])


def cmd_release(a):
    """SINGLE_USE_CODE_V1: let a card be used once more, for a camera that goes to a new family."""
    st = load()
    if not any(c["id"] == a.camera for c in st["cameras"]):
        sys.exit("No camera %s" % a.camera)
    db = gw_db()
    who = [r[0] for r in db.execute("SELECT u.email FROM grants gr JOIN users u ON u.id=gr.user_id WHERE gr.site_id=?", (a.camera,))]
    if who:
        sys.exit("People still have access to %s (%s). Remove them first:\n  python3 vigilctl.py grant --revoke --camera %s --email <email>"
                 % (a.camera, ", ".join(who), a.camera))
    db.execute("DELETE FROM site_prefs WHERE site_id=? AND key='claimed_at'", (a.camera,))
    db.commit()
    print("The card of %s works once more: the next person who types it becomes the owner." % a.camera)


def cmd_add_user(a):
    from werkzeug.security import generate_password_hash
    pw = a.password or secrets.token_urlsafe(9)
    c = gw_db()
    c.execute("INSERT INTO users (email, name, pw_hash, is_admin) VALUES (?,?,?,?)",
              (a.email.strip().lower(), a.name, generate_password_hash(pw), 1 if a.admin else 0))
    if "email_verified" in {r[1] for r in c.execute("PRAGMA table_info(users)")}:
        c.execute("UPDATE users SET email_verified=1 WHERE email=?", (a.email.strip().lower(),))   # added by hand: trusted
    c.commit()
    print("Account created: %s   password: %s   (they can change it in the app)" % (a.email, pw))


def cmd_reset_password(a):
    from werkzeug.security import generate_password_hash
    pw = secrets.token_urlsafe(9)
    c = gw_db()
    n = c.execute("UPDATE users SET pw_hash=? WHERE email=?", (generate_password_hash(pw),
                                                               a.email.strip().lower())).rowcount
    c.execute("DELETE FROM tokens WHERE user_id=(SELECT id FROM users WHERE email=?)", (a.email.strip().lower(),))
    c.commit()
    print("New password for %s: %s" % (a.email, pw) if n else "No such account")


def cmd_grant(a):
    st = load()
    if not any(c["id"] == a.camera for c in st["cameras"]):
        sys.exit("No camera %s" % a.camera)
    c = gw_db()
    u = c.execute("SELECT id FROM users WHERE email=?", (a.email.strip().lower(),)).fetchone()
    if not u:
        sys.exit("No account %s (add-user first)" % a.email)
    if a.revoke:
        c.execute("DELETE FROM grants WHERE user_id=? AND site_id=?", (u[0], a.camera))
    else:
        c.execute("INSERT OR REPLACE INTO grants VALUES (?,?,?)", (u[0], a.camera, a.role))
    c.commit()
    print(("Removed" if a.revoke else "Granted") + " %s -> %s" % (a.email, a.camera))


def cmd_users(_a):
    c = gw_db()
    for r in c.execute("SELECT u.email, u.name, u.is_admin, GROUP_CONCAT(g.site_id) FROM users u "
                       "LEFT JOIN grants g ON g.user_id=u.id GROUP BY u.id"):
        print("%-34s %-18s %-6s %s" % (r[0], r[1] or "", "admin" if r[2] else "", r[3] or ""))


def cmd_remove_user(a):
    """Removes a VIGIL account (a typo'd or test sign-up). Its cameras are not touched."""
    c = gw_db()
    row = c.execute("SELECT id, email FROM users WHERE email=?", (a.email.strip().lower(),)).fetchone()
    if not row:
        sys.exit("No account %s" % a.email)
    uid = row[0]
    for t in ("tokens", "grants", "push_tokens", "verify_codes"):
        try:
            c.execute("DELETE FROM %s WHERE user_id=?" % t, (uid,))
        except Exception:
            pass
    try:
        c.execute("DELETE FROM reset_codes WHERE email=?", (row[1],))
        c.execute("UPDATE audit SET user_id=NULL WHERE user_id=?", (uid,))
    except Exception:
        pass
    c.execute("DELETE FROM users WHERE id=?", (uid,))
    c.commit()
    print("Removed %s" % row[1])


def cmd_triage_token(_a):
    """ISSUES_V1: a new key for the AI triage agent (read the grouped crashes and mark the ones it
    drafted a fix for). Printed once; only its hash is kept. Running it again replaces the old one."""
    gw_db().close()
    import gateway
    import hashlib
    import secrets
    tok = "vt_" + secrets.token_urlsafe(24)
    c = gateway._issues_db()
    c.execute("INSERT OR REPLACE INTO gw_settings (key, value) VALUES ('triage_token_sha256', ?)",
              (hashlib.sha256(tok.encode()).hexdigest(),))
    c.commit()
    c.close()
    print("Triage key (shown once, give it only to the triage agent):\n\n  %s\n" % tok)


def cmd_issues(a):
    """ISSUES_V1: open app and server problems, most people affected first."""
    gw_db().close()
    import gateway
    rows = gateway.top_issues(days=a.days, limit=50, status=tuple(a.status.split(",")))
    if not rows:
        print("No %s issues in the last %d days." % (a.status, a.days))
    for i in rows:
        print("%-12s %-7s %-8s %3d people %4d times  last %s  %s" % (
            i["fp"], i["kind"], i["status"], i["people"], i["events"], i["last_seen"][5:16], i["title"][:80]))


def cmd_flaps(a):
    """STEADY_OFFLINE_V1: every time a camera went offline or came back, with why."""
    import json as _j
    f = os.path.join(DATA, "gateway", "camera_transitions.jsonl")
    rows = []
    try:
        rows = [_j.loads(l) for l in open(f) if l.strip()]
    except OSError:
        pass
    rows = [r for r in rows if not a.camera or r["site"] == a.camera][-a.n:]
    if not rows:
        print("No offline/online changes recorded yet (recording started with 'STEADY_OFFLINE_V1').")
    for r in rows:
        print("%s UTC  %-7s %-16s heartbeat %5ss ago  server %-11s box %-10s %s dBm  report %ss ago" % (
            r["at"], r["site"], r["what"], r.get("heartbeat_age_s"),
            "reachable" if r.get("camera_server_reachable") else "UNREACHABLE", r.get("box_state") or "-",
            r.get("box_signal_dbm") or "-", r.get("box_report_age_s")))


def cmd_tune(a):
    """CPU cores each camera's analysis may use (default 2)."""
    st = load()
    st["cpus_per_camera"] = a.cpus
    save(st)
    render(st)
    compose_up(st)
    print("Each camera may now use %.1f CPU cores." % a.cpus)


def cmd_plan(a):
    """PLAN_V1: what each home is on (pilot, trial, active, past_due, cancelled). A record for
    the app and for billing; it never switches monitoring off."""
    st = load()
    db = gw_db()
    import gateway
    if a.camera:
        c = next((c for c in st["cameras"] if c["id"] == a.camera), None)
        if not c:
            sys.exit("No camera %s" % a.camera)
        if a.plan not in gateway.PLANS:
            sys.exit("plan must be one of: " + ", ".join(gateway.PLANS))
        db.execute("INSERT OR REPLACE INTO site_prefs (site_id, key, value) VALUES (?,?,?)", (c["id"], "plan", a.plan))
        db.execute("INSERT OR REPLACE INTO site_prefs (site_id, key, value) VALUES (?,?,?)", (c["id"], "plan_until", a.until or ""))
        db.commit()
    prefs = {}
    for sid, k, v in db.execute("SELECT site_id, key, value FROM site_prefs"):
        prefs.setdefault(sid, {})[k] = v
    for c in st.get("cameras", []):
        p = prefs.get(c["id"], {})
        print("%-10s %-24s %-10s %s%s" % (c["id"], c.get("name", "")[:24], p.get("plan") or "pilot",
                                         ("until " + p["plan_until"]) if p.get("plan_until") else "",
                                         "   video locked" if p.get("video_locked") == "1" else ""))


def cmd_sensor(a):
    """SENSOR_V1: the secrets file for a bathroom radar that reports through this camera."""
    st = load()
    c = next((c for c in st["cameras"] if c["id"] == a.camera), None)
    if not c:
        sys.exit("No camera %s" % a.camera)
    if migrate(st):
        save(st)
        render(st)
    out = os.path.join(CONF, "sensor_%s_secrets.yaml" % c["id"])
    _write(out, "# VIGIL bathroom sensor for camera %s (%s). Keep private; save as secrets.yaml next to\n"
                "# hardware/bathroom-sensor/vigil-bathroom.yaml, then add the Wi-Fi lines.\n"
                'vigil_sensor_url: "https://%s/relay/%s/sensor"\nvigil_relay_key: "%s"\n'
                'wifi_ssid: ""\nwifi_password: ""\nsetup_password: "%s"\nota_password: "%s"\n'
                % (c["id"], c["name"], st["domain"], c["id"], c["sensor_key"],
                   secrets.token_urlsafe(9), secrets.token_urlsafe(12)), secret=True)
    print("Sensor settings: %s" % out)


def cmd_boxes(_a):
    """AUTOUPDATE_V1: every relay box, what it is doing and which code it runs."""
    try:
        raw = subprocess.run(["docker", "compose", "exec", "-T", "gateway", "cat", "/data/relay_status.json"],
                             cwd=HERE, capture_output=True, text=True, timeout=20).stdout
        boxes = json.loads(raw or "{}")
    except Exception:
        boxes = {}
    try:
        stable = subprocess.run(["git", "-C", os.path.dirname(HERE), "rev-parse", "--short=7", "HEAD"],
                                capture_output=True, text=True).stdout.strip()
    except Exception:
        stable = "?"
    print("Cloud runs %s\n" % stable)
    print("%-10s %-8s %-20s %-18s %-8s %s" % ("CAMERA", "BOX", "STATE", "WI-FI", "SIGNAL", "CODE"))
    for c in load().get("cameras", []):
        if c.get("removed"):
            continue
        if c.get("remote_url") or c.get("pull_url"):       # SETUP_NOBOX_V1
            print("%-10s %-8s %s" % (c["id"], "none", "has its own computer; no box to set up"))
            continue
        b = boxes.get(c["id"]) or {}
        age = time.time() - b["at"] if b.get("at") else None
        seen = "online" if age is not None and age < 45 else ("never" if age is None else
               "%dm ago" % (age // 60) if age < 7200 else "%dh ago" % (age // 3600))
        print("%-10s %-8s %-20s %-18s %-8s %s" % (
            c["id"], seen, (b.get("state") or "-")[:20], (b.get("wifi") or "-")[:18],
            ("%s dBm" % b["signal_dbm"]) if b.get("signal_dbm") is not None else "-", (b.get("code") or "-")[:7])
            + ("   carried by VIGIL-%s" % b["box"] if b.get("box") and b["box"] != c["id"] else ""))


def cmd_apns(a):
    """APPLE_PUSH_V1: switch on alerts straight to the VIGIL app. The key comes from
    developer.apple.com > Keys > + > Apple Push Notifications service (a .p8 file)."""
    with open(a.key_file) as f:
        key = f.read()
    if "PRIVATE KEY" not in key:
        sys.exit("That file is not an Apple .p8 key.")
    _write(os.path.join(CONF, "apns_key.p8"), key, secret=True)
    _write(os.path.join(CONF, "apns.json"), json.dumps({"key_id": a.key_id, "team_id": a.team_id,
                                                        "bundle_id": a.bundle_id}, indent=1), secret=True)
    print("Apple push is on. Phones get alerts from the VIGIL app within a minute.")


def cmd_add_remote(a):
    """REMOTE_SITE_V1: put a camera that already has its own VIGIL server (the home
    Jetson) behind VIGIL Cloud: same accounts, app, alerts by email and push."""
    st = load()
    if any(c["id"] == a.id for c in st["cameras"] if not c.get("removed")):
        sys.exit("A camera called %s already exists." % a.id)
    c = {"id": a.id, "name": a.name, "home": a.home or "", "room": "", "tz": a.tz or "",
         "api_key": secrets.token_urlsafe(24), "stream_user": "cam_" + a.id,
         "stream_pass": secrets.token_urlsafe(18), "ntfy_topic": "vigil-" + secrets.token_hex(12),
         "setup_code": new_setup_code(st), "srt_passphrase": secrets.token_hex(16),
         "remote_url": a.url.rstrip("/"), "remote_key": a.key}
    st["cameras"].append(c)
    save(st)
    render(st)
    compose_up(st)
    print("Added %s (%s) at %s" % (a.id, a.name, c["remote_url"]))
    print("Setup code: %s   (in the app: Settings, Account, Add a camera)" % c["setup_code"])
    print("Alerts from it reach the app if that server has this push address:")
    print("  https://%s/internal/push/%s" % (st["domain"], a.id))


def cmd_apply(_a):
    st = load()
    render(st)
    compose_up(st)


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("init"); s.add_argument("--domain", required=True); s.add_argument("--cpus", type=float, default=2)
    s.set_defaults(f=cmd_init)
    s = sub.add_parser("add-camera"); s.add_argument("--name", required=True); s.add_argument("--home")
    s.add_argument("--room"); s.add_argument("--tz", default="UTC"); s.add_argument("--id")
    s.add_argument("--pull-url", help="RTSP address the cloud can reach, for cameras that cannot push")
    s.add_argument("--hospital", action="store_true", help="patient bed: bed-exit alerts at any hour, not just at night")
    s.add_argument("--floor-alert-s", type=int, default=60, help="alert after this long on the floor (0 = off)")
    s.add_argument("--no-face", action="store_true", dest="no_face",
                   help="do not use face matching to tell people apart on this camera")
    s.set_defaults(f=cmd_add_camera)
    sub.add_parser("cameras").set_defaults(f=cmd_cameras)
    s = sub.add_parser("camera-url"); s.add_argument("camera"); s.set_defaults(f=cmd_camera_url)
    s = sub.add_parser("card"); s.add_argument("camera"); s.add_argument("--tapo-user"); s.add_argument("--tapo-pass")
    s.add_argument("--app-link", help="where to get the app, e.g. the TestFlight link"); s.add_argument("--contact", dest="help",
        help="who to contact, e.g. an email address"); s.set_defaults(f=cmd_card)
    s = sub.add_parser("edit-camera"); s.add_argument("camera"); s.add_argument("--name"); s.add_argument("--home")
    s.add_argument("--room"); s.add_argument("--tz"); s.add_argument("--pull-url", dest="pull_url")
    s.add_argument("--floor-alert-s", type=int, dest="floor_alert_s"); s.add_argument("--hospital", choices=["on", "off"])
    s.add_argument("--face", choices=["on", "off"], help="face matching on this camera")
    s.add_argument("--new-falls", choices=["on", "off"], dest="new_falls", help="the newest fall rules on this camera (on unless turned off)")
    s.set_defaults(f=cmd_edit_camera)
    s = sub.add_parser("remove-camera"); s.add_argument("camera"); s.set_defaults(f=cmd_remove_camera)
    s = sub.add_parser("lost-box"); s.add_argument("camera"); s.add_argument("--yes", action="store_true", help="do not ask")
    s.set_defaults(f=cmd_lost_box)
    s = sub.add_parser("reset-box"); s.add_argument("camera"); s.set_defaults(f=cmd_reset_box)
    s = sub.add_parser("release"); s.add_argument("camera"); s.set_defaults(f=cmd_release)
    s = sub.add_parser("add-user"); s.add_argument("--email", required=True); s.add_argument("--name", default="")
    s.add_argument("--password"); s.add_argument("--admin", action="store_true"); s.set_defaults(f=cmd_add_user)
    s = sub.add_parser("reset-password"); s.add_argument("--email", required=True); s.set_defaults(f=cmd_reset_password)
    s = sub.add_parser("grant"); s.add_argument("--email", required=True); s.add_argument("--camera", required=True)
    s.add_argument("--role", default="caregiver"); s.add_argument("--revoke", action="store_true")
    s.set_defaults(f=cmd_grant)
    sub.add_parser("users").set_defaults(f=cmd_users)
    s = sub.add_parser("remove-user"); s.add_argument("--email", required=True); s.set_defaults(f=cmd_remove_user)
    sub.add_parser("apply").set_defaults(f=cmd_apply)
    sub.add_parser("boxes").set_defaults(f=cmd_boxes)
    s = sub.add_parser("sensor"); s.add_argument("camera"); s.set_defaults(f=cmd_sensor)
    s = sub.add_parser("add-remote"); s.add_argument("--id", required=True); s.add_argument("--name", required=True)
    s.add_argument("--url", required=True, help="e.g. http://100.64.0.10:5001")
    s.add_argument("--key", required=True, help="that server's VIGIL_API_KEY")
    s.add_argument("--home"); s.add_argument("--tz"); s.set_defaults(f=cmd_add_remote)
    s = sub.add_parser("apns"); s.add_argument("--key-file", required=True); s.add_argument("--key-id", required=True)
    s.add_argument("--team-id", required=True); s.add_argument("--bundle-id", default="com.rushilmohan.vigilapp")
    s.set_defaults(f=cmd_apns)
    sub.add_parser("triage-token").set_defaults(f=cmd_triage_token)
    s = sub.add_parser("flaps"); s.add_argument("camera", nargs="?"); s.add_argument("-n", type=int, default=40)
    s.set_defaults(f=cmd_flaps)
    s = sub.add_parser("issues"); s.add_argument("--days", type=int, default=14)
    s.add_argument("--status", default="open,drafted"); s.set_defaults(f=cmd_issues)
    s = sub.add_parser("tune"); s.add_argument("--cpus", type=float, required=True); s.set_defaults(f=cmd_tune)
    s = sub.add_parser("plan"); s.add_argument("camera", nargs="?"); s.add_argument("plan", nargs="?", default="pilot")
    s.add_argument("--until", help="paid or pilot end date, e.g. 2027-01-31"); s.set_defaults(f=cmd_plan)
    a = p.parse_args()
    a.f(a)


if __name__ == "__main__":
    main()
