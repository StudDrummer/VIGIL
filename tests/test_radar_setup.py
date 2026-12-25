"""RADAR_SETUP_V1 and WIFI_CHECK_V1 on a pretend Raspberry Pi: turned on, twice, off again, and nothing else changed."""
import os
import stat
import subprocess
import tempfile

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
SETUP = os.path.join(ROOT, "relay", "radar", "radar_setup.sh")
CMD0 = "console=serial0,115200 console=tty1 root=PARTUUID=ab-02 rootfstype=ext4 fsck.repair=yes rootwait cfg80211.ieee80211_regdom=US\n"
CFG0 = "dtparam=audio=on\n[cm5]\ndtoverlay=dwc2,dr_mode=host\n"


def put(text, *p):
    with open(os.path.join(*p), "w") as f:
        f.write(text)


def rd(*p):
    with open(os.path.join(*p)) as f:
        return f.read()


def pi(boot="boot/firmware"):
    r = tempfile.mkdtemp()
    os.makedirs(os.path.join(r, boot))
    os.makedirs(os.path.join(r, "dev"))
    put(CFG0, r, boot, "config.txt")
    put(CMD0, r, boot, "cmdline.txt")
    return r


def sh(root, *a, script=SETUP, **env):
    p = subprocess.run(["bash", script] + list(a), capture_output=True, text=True, env=dict(os.environ, VIGIL_ROOT=root, **env))
    return p.returncode, p.stdout + p.stderr


def test_on_twice_and_undo():
    for boot in ("boot/firmware", "boot"):                       # newer and older Raspberry Pi OS
        r = pi(boot)
        code, out = sh(r)
        assert code == 0 and "sudo reboot" in out, out
        cfg, cmd = rd(r, boot, "config.txt"), rd(r, boot, "cmdline.txt")
        assert cfg.startswith(CFG0) and "[all]\nenable_uart=1\ndtoverlay=disable-bt\n" in cfg
        assert cmd == CMD0.replace("console=serial0,115200 ", "") and cmd.count("\n") == 1     # still one line
        for f in ("vigil_radar.py", "radar_sim.py", "radar_setup.sh"):
            assert os.access(os.path.join(r, "opt/vigil-radar", f), os.X_OK)
        os.symlink("ttyAMA0", os.path.join(r, "dev/serial0"))
        code, out = sh(r)                                        # again: nothing changes
        assert code == 0 and "sudo reboot" not in out and rd(r, boot, "config.txt") == cfg and rd(r, boot, "cmdline.txt") == cmd, out
        assert sh(r, "--status")[0] == 0
        code, out = sh(r, "--undo")
        assert code == 0 and rd(r, boot, "config.txt") == CFG0 and rd(r, boot, "cmdline.txt") == CMD0, out
        assert sh(r, "--status")[0] == 1
        assert not [f for f in os.listdir(os.path.join(r, boot)) if f.endswith(".new")]


def test_strange_boot_file_is_left_alone():
    r = pi()
    put("console=serial0,115200\n", r, "boot/firmware/cmdline.txt")
    code, out = sh(r)
    assert code == 1 and rd(r, "boot/firmware/cmdline.txt") == "console=serial0,115200\n", out


def test_live_service():
    r = pi()
    sh(r)
    unit = os.path.join(r, "etc/systemd/system/vigil-radar.service")
    for bad in (["--live-on"], ["--live-on", "30"], ["--live-on", "244", 'x" ; reboot "']):
        assert sh(r, *bad)[0] == 1
    assert not os.path.exists(unit)
    code, out = sh(r, "--live-on", "244", "Upstairs Bath")
    u = rd(unit)
    assert code == 0 and '--height 244 --room "Upstairs Bath" --sensor-id "radar-upstairs-bath"' in u and "Restart=always" in u, u
    sh(r, "--undo")
    assert not os.path.exists(unit)


def test_downloads_are_all_or_nothing():
    r = pi()
    sh(r)
    inst = os.path.join(r, "opt/vigil-radar/radar_setup.sh")
    before = rd(r, "opt/vigil-radar/vigil_radar.py")
    web = tempfile.mkdtemp()
    code, out = sh(r, script=inst, VIGIL_RAW="file:///no/such")                   # no internet
    assert code == 0 and "keeping the copy" in out, out
    put(before[:len(before) // 2] + "\n(((", web, "vigil_radar.py")                # half a file arrived
    put(rd(ROOT, "relay/radar/radar_sim.py"), web, "radar_sim.py")
    put(rd(ROOT, "relay/radar/radar_charts.py"), web, "radar_charts.py")          # RADAR_CHARTS_V1
    put(rd(SETUP), web, "radar_setup.sh")
    code, out = sh(r, script=inst, VIGIL_RAW="file://" + web)
    assert "keeping the copy" in out and rd(r, "opt/vigil-radar/vigil_radar.py") == before, out
    put(before + "# newer\n", web, "vigil_radar.py")
    code, out = sh(r, script=inst, VIGIL_RAW="file://" + web)
    assert "installed" in out and rd(r, "opt/vigil-radar/vigil_radar.py").endswith("# newer\n"), out
    # the very first time, downloaded alone from a temporary folder
    r2, lone = pi(), tempfile.mkdtemp()
    put(rd(SETUP), lone, "s.sh")
    code, out = sh(r2, script=os.path.join(lone, "s.sh"), VIGIL_RAW="file://" + web)
    assert code == 0 and "installed" in out, out
    code, out = sh(pi(), script=os.path.join(lone, "s.sh"), VIGIL_RAW="file:///no/such")
    assert code == 1 and "box's internet" in out, out


def wifi(sig, others=(), loss=0, thr="0x0"):
    d = tempfile.mkdtemp()
    scan = "BSS aa:aa:aa:aa:aa:01(on wlan0) -- associated\\n\\tfreq: 2437\\n\\tsignal: %d.00 dBm\\n\\tSSID: Home\\n" % sig
    for i, (name, s, f) in enumerate(others):
        scan += "BSS bb:bb:bb:bb:bb:%02x(on wlan0)\\n\\tfreq: %d.0\\n\\tsignal: %d.00 dBm\\n\\tSSID: %s\\n" % (i, f, s, name)
    tools = {
        "iw": 'case "$*" in *link*) printf "Connected to aa:aa:aa:aa:aa:01 (on wlan0)\\n\\tSSID: Home\\n\\tfreq: 2437\\n\\tsignal: %d dBm\\n";; *scan*) printf "%s";; esac' % (sig, scan),
        "ip": 'echo "default via 192.168.1.1 dev wlan0"',
        "ping": 'echo "20 packets transmitted, 19 received, %d%% packet loss, time 1ms"; echo "rtt min/avg/max/mdev = 1.0/7.5/30.0/2.0 ms"' % loss,
        "vcgencmd": "echo throttled=%s" % thr}
    for n, body in tools.items():
        p = os.path.join(d, n)
        put("#!/bin/bash\n" + body + "\n", p)
        os.chmod(p, os.stat(p).st_mode | stat.S_IEXEC)
    p = subprocess.run(["bash", os.path.join(ROOT, "relay", "wifi_check.sh")], capture_output=True, text=True,
                       env=dict(os.environ, PATH=d + ":" + os.environ["PATH"], VIGIL_TEST="1", VIGIL_SAMPLES="3"))
    return p.returncode, p.stdout + p.stderr


def test_wifi_check():
    code, out = wifi(-41)
    assert code == 0 and "strong" in out and "Nothing to fix" in out, out
    code, out = wifi(-81, loss=12)
    assert code == 1 and "(weak)" in out and "closer to the router" in out and "12%" in out, out
    code, out = wifi(-81, others=[("Home", -55, 2412)])
    assert "holds on to a far one" in out and "-55" in out, out
    code, out = wifi(-60, others=[("N%d" % i, -60, 2437) for i in range(4)], loss=20)
    assert "4 neighbors" in out, out
    code, out = wifi(-50, thr="0x40000")
    assert "Nothing" in out, out                                 # slowed for heat once is not weak power
    code, out = wifi(-50, thr="0x10000")
    assert "Weak power" in out, out


if __name__ == "__main__":
    for n, f in sorted(globals().items()):
        if n.startswith("test_") and callable(f):
            f()
            print("ok ", n)
