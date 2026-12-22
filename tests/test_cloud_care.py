"""BACKUP_V1 and DISK_WATCH_V1: a copy made while a camera is writing is whole and private, old copies are
cleared, a file that cannot be copied is named instead of hidden, and a filling disk shows in the daily email."""
import json
import os
import sqlite3
import stat
import sys
import tarfile
import tempfile
from collections import namedtuple

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "cloud"))
sys.path.insert(0, os.path.join(HERE, "..", "cloud", "gateway"))
import backup  # noqa: E402


def test_backup():
    root, dest = tempfile.mkdtemp(), os.path.join(tempfile.mkdtemp(), "b")
    for d in ("config", "data/gateway", "data/sites/home01/photos", "data/caddy"):
        os.makedirs(os.path.join(root, d))
    open(os.path.join(root, "config/sites.json"), "w").write("{}")
    open(os.path.join(root, "data/caddy/cert"), "w").write("x")
    open(os.path.join(root, "data/sites/home01/photos/p1.jpg"), "wb").write(b"jpg")
    db = os.path.join(root, "data/sites/home01/vigil.db")
    live = sqlite3.connect(db)
    live.execute("PRAGMA journal_mode=WAL")
    live.execute("CREATE TABLE persons (name TEXT)")
    live.executemany("INSERT INTO persons VALUES (?)", [("p%d" % i,) for i in range(500)])
    live.commit()                                                 # still only in the -wal file
    live.execute("INSERT INTO persons VALUES ('half written')")   # a camera in the middle of writing
    out, n, skipped = backup.make(root, dest, keep=3, now=1_700_000_000)
    assert n == 3 and not skipped, (n, skipped)
    assert stat.S_IMODE(os.stat(out).st_mode) == 0o600 and stat.S_IMODE(os.stat(dest).st_mode) == 0o700
    names = tarfile.open(out).getnames()
    assert "data/sites/home01/vigil.db" in names and not [x for x in names if "wal" in x or "caddy" in x], names
    assert backup.check(out) == (1, [])
    t = os.path.join(tempfile.mkdtemp(), "x.db")
    open(t, "wb").write(tarfile.open(out).extractfile("data/sites/home01/vigil.db").read())
    assert sqlite3.connect(t).execute("SELECT COUNT(*) FROM persons").fetchone()[0] == 500
    for i in range(1, 6):
        backup.make(root, dest, keep=3, now=1_700_000_000 + i * 86400)
    assert len(os.listdir(dest)) == 3, os.listdir(dest)
    live.close()
    open(db, "r+b").write(b"SQLite format 3\x00" + b"\xff" * 5000)      # a damaged database is reported, not hidden
    _, _, skipped = backup.make(root, dest, keep=3, now=1_700_900_000)
    assert skipped and "vigil.db" in skipped[0], skipped


def test_needs_root():
    """BACKUP_ROOT_V1: databases the containers own must be copied, not skipped."""
    root = tempfile.mkdtemp()
    os.makedirs(os.path.join(root, "data/sites/home01"))
    p = os.path.join(root, "data/sites/home01/vigil.db")
    open(p, "w").close()
    real = os.access
    try:
        assert not backup.needs_root(root)
        os.access = lambda q, m: q != p
        assert backup.needs_root(root), "a database this account cannot write"
        os.access = lambda q, m: q != os.path.dirname(p)
        assert backup.needs_root(root), "a folder this account cannot write"
    finally:
        os.access = real


def test_disk():
    tmp = tempfile.mkdtemp()
    os.makedirs(os.path.join(tmp, "config"))
    json.dump({"sites": []}, open(os.path.join(tmp, "config", "sites.json"), "w"))
    os.environ.update(VIGIL_CONFIG=os.path.join(tmp, "config"), VIGIL_DATA=os.path.join(tmp, "data"), VIGIL_WATCHDOG="0")
    import gateway
    U = namedtuple("U", "total used free")
    gateway.shutil.disk_usage = lambda p: U(100 * 10**9, 91 * 10**9, 9 * 10**9)
    assert gateway.disk_line() == "Cloud server disk: 91% used, 9 GB free   <-- nearly full"
    gateway.shutil.disk_usage = lambda p: U(100 * 10**9, 40 * 10**9, 60 * 10**9)
    assert gateway.disk_line() == "Cloud server disk: 40% used, 60 GB free"

    def broken(p):
        raise OSError("x")
    gateway.shutil.disk_usage = broken
    assert "could not" in gateway.disk_line()
    sent = []
    gateway._admin_emails = lambda: ["a@x.com"]
    gateway.send_email = lambda to, subject, body: sent.append((subject, body))
    gateway.shutil.disk_usage = lambda p: U(100 * 10**9, 91 * 10**9, 9 * 10**9)
    import calendar
    assert gateway.fleet_digest(calendar.timegm((2026, 12, 22, gateway.DIGEST_HOUR_UTC, 5, 0)))
    assert "1 need" in sent[0][0] and "nearly full" in sent[0][1], sent


if __name__ == "__main__":
    test_backup()
    test_needs_root()
    test_disk()
    print("ok")
