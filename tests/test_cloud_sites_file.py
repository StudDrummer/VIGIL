"""MULTI_CAM_V1 / SETUP_NOBOX_V1: the settings file vigilctl writes for the gateway says which cameras
have a box, and carries what a box needs to send another camera's video."""
import json
import os
import sys
import tempfile

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "cloud"))
import vigilctl as v  # noqa: E402

T = tempfile.mkdtemp()
v.HERE, v.CONF, v.DATA, v.STATE = T, os.path.join(T, "config"), os.path.join(T, "data"), os.path.join(T, "config", "state.json")


def test_sites_file():
    def c(i, **k):
        return dict({"id": i, "name": i, "api_key": "a", "stream_user": "cam_" + i, "stream_pass": "p" + i, "ntfy_topic": "t"}, **k)
    v.render({"domain": "x.test", "reader_pass": "r", "cameras": [c("home00", remote_url="http://j", remote_key="k"), c("home01"),
                                                                  c("pull1", pull_url="rtsp://y"), c("gone", removed=True)]})
    p = os.path.join(T, "config", "sites.json")
    s = {x["id"]: x for x in json.load(open(p))["sites"]}
    assert oct(os.stat(p).st_mode)[-3:] == "600"
    assert set(s) == {"home00", "home01", "pull1"}
    assert s["home00"]["remote"] and "stream" not in s["home00"]
    assert s["pull1"]["no_box"] and "stream" not in s["pull1"]
    st = s["home01"]["stream"]
    assert st["stream_pass"] == "phome01" and len(st["srt_passphrase"]) == 32 and st["rtmp"].startswith("rtmp://x.test:1935/home01?")
    mtx = open(os.path.join(T, "config", "mediamtx.yml")).read()
    assert "srtPublishPassphrase: " + st["srt_passphrase"] in mtx          # the same one the video server expects


if __name__ == "__main__":
    test_sites_file(); print("ok")
