#!/usr/bin/env python3
"""
BACKUP_V1: one safe copy of everything VIGIL Cloud cannot rebuild: people's accounts, every camera's
database and photos, and the settings that connect the boxes. Code and video are not in it (code is on
GitHub, video is never stored).

Run on the cloud server:

  python3 ~/VIGIL/cloud/backup.py                 make a copy now, keep the newest 7
  python3 ~/VIGIL/cloud/backup.py --check FILE    prove that a copy can be read back

Copies go to ~/vigil-backups, readable by this account only. Databases are copied with SQLite's own
backup, so a copy made while the cameras are writing is still whole. A copy holds private data and is
not updated when someone deletes a person or an account, so it is run by hand until the owner decides
how long copies may be kept and the privacy page says so.
"""
import argparse
import os
import sqlite3
import sys
import tarfile
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
SKIP_DIRS = {"caddy", "__pycache__", "models", "replays"}
SKIP_ENDS = ("-wal", "-shm", "-journal", ".log", ".jsonl", ".pt", ".engine", ".onnx", ".mp4", ".jpg.tmp")
MAX_FILE = 200 * 1024 * 1024


def is_db(path):
    try:
        with open(path, "rb") as f:
            return f.read(16) == b"SQLite format 3\x00"
    except OSError:
        return False


def needs_root(root=HERE):
    """BACKUP_ROOT_V1: the camera containers own their databases, and SQLite must be able to write next to a
    database that is in use even to read it. Without that the databases themselves were left out of the copy."""
    for base, _dirs, files in os.walk(os.path.join(root, "data"), onerror=lambda e: None):
        for f in files:
            p = os.path.join(base, f)
            if f.endswith(".db") and not (os.access(p, os.W_OK) and os.access(base, os.W_OK)):
                return True
    return False


def make(root=HERE, dest=None, keep=7, now=None):
    dest = dest or os.path.expanduser("~/vigil-backups")
    os.makedirs(dest, mode=0o700, exist_ok=True)
    out = os.path.join(dest, "vigil-%s.tar.gz" % time.strftime("%Y%m%d-%H%M%S", time.localtime(now)))
    part = out + ".part"
    n, skipped = 0, []
    fd = os.open(part, os.O_CREAT | os.O_WRONLY | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as raw, tarfile.open(fileobj=raw, mode="w:gz") as tar, tempfile.TemporaryDirectory(dir=dest) as tmp:
        for top in ("config", "data"):
            for base, dirs, files in os.walk(os.path.join(root, top)):
                dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
                for f in files:
                    p = os.path.join(base, f)
                    rel = os.path.relpath(p, root)
                    if f.endswith(SKIP_ENDS) or os.path.islink(p):
                        continue
                    try:
                        if is_db(p):
                            t = os.path.join(tmp, "copy.db")
                            src, dst = sqlite3.connect("file:%s?mode=ro" % p, uri=True, timeout=30), sqlite3.connect(t)
                            src.backup(dst)
                            src.close(); dst.close()
                            tar.add(t, rel)
                            os.remove(t)
                        elif os.path.getsize(p) <= MAX_FILE:
                            tar.add(p, rel)
                        else:
                            skipped.append(rel)
                            continue
                        n += 1
                    except (OSError, sqlite3.Error) as e:
                        skipped.append("%s (%s)" % (rel, e))
    os.replace(part, out)
    old = sorted(f for f in os.listdir(dest) if f.startswith("vigil-") and f.endswith(".tar.gz"))
    for f in old[:-keep]:
        os.remove(os.path.join(dest, f))
    return out, n, skipped


def check(path):
    """Unpack into a temporary folder and ask SQLite whether every database is whole."""
    dbs, bad = 0, []
    with tempfile.TemporaryDirectory() as tmp, tarfile.open(path) as tar:
        for m in tar.getmembers():
            if not m.isfile():
                continue
            t = os.path.join(tmp, "f")
            with open(t, "wb") as w:
                w.write(tar.extractfile(m).read())
            if is_db(t):
                dbs += 1
                c = sqlite3.connect(t)
                try:
                    ok = c.execute("PRAGMA integrity_check").fetchone()[0]
                except sqlite3.Error as e:
                    ok = str(e)
                c.close()
                if ok != "ok":
                    bad.append("%s: %s" % (m.name, ok))
    return dbs, bad


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--check")
    a = ap.parse_args()
    if not a.check and os.geteuid() != 0 and needs_root():
        os.execvp("sudo", ["sudo", "env", "HOME=" + os.path.expanduser("~"), sys.executable, os.path.abspath(__file__)])
    path = a.check
    if not path:
        path, n, skipped = make()
        print("Saved %d files to %s (%.1f MB)" % (n, path, os.path.getsize(path) / 1e6))
        for x in skipped:
            print("  NOT saved: %s" % x)
    dbs, bad = check(path)
    print("Checked: %d databases, %s" % (dbs, "all whole" if not bad else "PROBLEM: " + "; ".join(bad)))
    sys.exit(1 if bad or (not a.check and skipped) else 0)
