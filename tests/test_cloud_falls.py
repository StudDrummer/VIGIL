"""FALL_V5_CLOUD_V1: cloud cameras run the newest fall rules, and one home can turn them off."""
import os, re, sys, tempfile, types
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "cloud"))
import vigilctl as v  # noqa: E402

d = tempfile.mkdtemp()
v.HERE = d; v.CONF = os.path.join(d, "config"); v.STATE = os.path.join(v.CONF, "state.json")
v.compose_up = lambda st, quiet=False: None
os.makedirs(v.CONF)
v.save({"domain": "api.example.com", "reader_pass": "r", "cameras": []})
for cid in ("home01", "home02"):
    v.cmd_add_camera(types.SimpleNamespace(id=cid, name="H - " + cid, home="", room="", tz="UTC", pull_url=None, hospital=False, floor_alert_s=60, no_face=False, domain=None))


def rules():
    return re.findall(r'VIGIL_FALL_V5: "(\d)"', open(os.path.join(d, "docker-compose.yml")).read())


assert rules() == ["1", "1"], rules()
edit = lambda x: v.cmd_edit_camera(types.SimpleNamespace(camera="home02", name=None, home=None, room=None, tz=None, pull_url=None, floor_alert_s=None, hospital=None, face=None, new_falls=x))
edit("off"); assert rules() == ["1", "0"], rules()
edit(None); assert rules() == ["1", "0"], "another edit must not change it"
edit("on"); assert rules() == ["1", "1"], rules()
st = v.load(); st["fall_v5"] = False; v.save(st); v.render(st)
assert rules() == ["0", "1"], "the setting of the whole server still works"
print("ALL PASS")
