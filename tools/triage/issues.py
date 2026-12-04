#!/usr/bin/env python3
"""ISSUES_V1: the triage agent's (and your) window onto VIGIL's grouped crashes and errors.

  VIGIL_TRIAGE_TOKEN=vt_... python3 tools/triage/issues.py list            open issues, most people first
  VIGIL_TRIAGE_TOKEN=vt_... python3 tools/triage/issues.py show <issue>    one issue with its latest reports
  VIGIL_TRIAGE_TOKEN=vt_... python3 tools/triage/issues.py mark <issue> drafted --note ai-fix/<issue>
  VIGIL_TRIAGE_TOKEN=vt_... python3 tools/triage/issues.py mark <issue> fixed --build "1.0 (19)"

The key comes from `python3 vigilctl.py triage-token` on the cloud server. It can only read issues
(no emails in them) and change an issue's status. Never commit it.
"""
import argparse
import json
import os
import sys
import urllib.request

GATEWAY = os.environ.get("VIGIL_GATEWAY", "https://api.vigilhealth.me").rstrip("/")


def call(path, body=None):
    tok = os.environ.get("VIGIL_TRIAGE_TOKEN", "")
    if not tok:
        sys.exit("Set VIGIL_TRIAGE_TOKEN (from: python3 vigilctl.py triage-token on the cloud server).")
    req = urllib.request.Request(GATEWAY + path, data=json.dumps(body).encode() if body is not None else None,
                                 headers={"X-VIGIL-Triage": tok, "Content-Type": "application/json"},
                                 method="POST" if body is not None else "GET")
    with urllib.request.urlopen(req, timeout=20) as r:
        return json.loads(r.read().decode())


def main():
    p = argparse.ArgumentParser()
    sub = p.add_subparsers(dest="cmd", required=True)
    l = sub.add_parser("list"); l.add_argument("--status", default="open"); l.add_argument("--days", type=int, default=14)
    l.add_argument("--json", action="store_true")
    s = sub.add_parser("show"); s.add_argument("fp")
    m = sub.add_parser("mark"); m.add_argument("fp"); m.add_argument("status", choices=["open", "drafted", "fixed", "ignored"])
    m.add_argument("--note", default=""); m.add_argument("--build", default="")
    a = p.parse_args()
    if a.cmd == "list":
        d = call("/triage/issues?status=%s&days=%d" % (a.status, a.days))
        if a.json:
            print(json.dumps(d["issues"], indent=1)); return
        if not d["issues"]:
            print("No %s issues in the last %d days." % (a.status, a.days))
        for i in d["issues"]:
            print("%-12s %-7s %2d people %4d times  last %s  apps %s\n             %s" % (
                i["fp"], i["kind"], i["people"], i["events"], i["last_seen"][5:16], ",".join(i["apps"][-3:]), i["title"]))
    elif a.cmd == "show":
        d = call("/triage/issues?status=open,drafted,fixed,ignored&days=90&limit=200")
        hit = [i for i in d["issues"] if i["fp"] == a.fp]
        if not hit:
            sys.exit("No issue %s in the last 90 days." % a.fp)
        print(json.dumps(hit[0], indent=1))
    else:
        print(json.dumps(call("/triage/issues/" + a.fp, {"status": a.status, "note": a.note, "fixed_in": a.build})))


if __name__ == "__main__":
    main()
