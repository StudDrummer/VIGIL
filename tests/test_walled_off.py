"""WALLED_FAST_V1: relay/walled_off.sh, with a pretend Tailscale. It must find an open door, must not call a box walled off
when one is open, and must not take minutes when every door is shut (it looked frozen on home01)."""
import json, os, socket, subprocess, tempfile, time

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPT = os.path.join(HERE, "..", "relay", "walled_off.sh")


def run(peers, slow=False):
    with tempfile.TemporaryDirectory() as d:
        status = {"Peer": {str(i): {"TailscaleIPs": [ip], "Online": on, "HostName": n} for i, (ip, on, n) in enumerate(peers)}}
        with open(os.path.join(d, "tailscale"), "w") as f:
            f.write("#!/bin/bash\ncat <<'E'\n%s\nE\n" % json.dumps(status))
        if slow:    # a shut door: nothing answers until the 3 s are up
            with open(os.path.join(d, "timeout"), "w") as f:
                f.write("#!/bin/bash\nsleep 3\nexit 124\n")
            os.chmod(os.path.join(d, "timeout"), 0o755)
        os.chmod(os.path.join(d, "tailscale"), 0o755)
        t = time.time()
        p = subprocess.run(["bash", SCRIPT], capture_output=True, text=True, timeout=120,
                           env=dict(os.environ, PATH=d + ":" + os.environ["PATH"]))
        return p.returncode, p.stdout, time.time() - t


def test_an_open_door_is_found():
    s = socket.socket()
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    s.bind(("127.0.0.9", 5001)); s.listen()
    code, out, _ = run([("127.0.0.9", True, "my mac"), ("127.0.0.8", False, "phone")])
    s.close()
    assert code == 1 and "REACHABLE  my-mac, port 5001" in out and "\nNOT WALLED OFF" in out, out
    assert "off right now: phone" in out, out


def test_all_shut_is_quick_and_says_so():
    code, out, took = run([("127.0.0.%d" % i, True, "pc%d" % i) for i in range(11, 16)], slow=True)
    assert code == 0 and "\nWALLED OFF" in out and "NOT WALLED" not in out, out
    assert took < 20, "took %.0f s" % took


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn(); print("ok", name)
