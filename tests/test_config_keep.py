"""CONFIG_KEEP_V1: saving one setting never erases another. Choosing whose Apple Watch it is used to send no
emergency number, and the camera then forgot the number a family relies on after a fall."""
import os
import re
import sqlite3

SRC = open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "jetson-backend", "Server.py"), encoding="utf-8").read()


def load(conn):
    body = re.search(r"(def config_set\(\):.*?)\n\n# WATCH_OWNER_V2", SRC, re.S).group(1)
    sent = {}

    class Keep:
        def __getattr__(self, n):
            return (lambda: None) if n == "close" else getattr(conn, n)
    ns = {"request": type("R", (), {"get_json": staticmethod(lambda *a, **k: dict(sent))}), "jsonify": lambda d: d, "get_db": Keep}
    exec(body, ns)

    def post(d):
        sent.clear(); sent.update(d)
        assert ns["config_set"]()["status"] == "ok"
        return conn.execute("SELECT resident_name,emergency_phone,emergency_email,resident_height_cm,has_apple_watch FROM config").fetchone()
    return post


def test_keep():
    c = sqlite3.connect(":memory:")
    c.execute("CREATE TABLE config (id INTEGER, resident_name, emergency_phone, emergency_email, resident_height_cm, updated_at,"
              " resident_weight_kg, resident_age, units, has_apple_watch)")
    c.execute("INSERT INTO config (id) VALUES (1)")
    post = load(c)
    assert post({"resident_name": "A", "emergency_phone": "+1206", "emergency_email": "e", "resident_height_cm": 165}) == ("A", "+1206", "e", 165, None)
    assert post({"resident_name": "A", "resident_height_cm": 165, "units": "us", "has_apple_watch": 1}) == ("A", "+1206", "e", 165, 1)
    assert post({}) == ("A", "+1206", "e", 165, 1)
    assert post({"emergency_phone": None}) == ("A", None, "e", 165, 1), "clearing it on purpose still works"
    c.execute("UPDATE config SET resident_height_cm=NULL")
    assert post({"resident_name": "B"})[3] == 170, "a camera without a height still gets the usual starting height"


if __name__ == "__main__":
    test_keep()
    print("ok")
