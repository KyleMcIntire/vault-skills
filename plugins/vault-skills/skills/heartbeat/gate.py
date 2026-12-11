#!/usr/bin/env python3
"""Token-free half of a heartbeat run: collect new Jira, mail and calendar candidates.

Read-only toward Jira, mail and the calendar. Usage:
  gate.py [flags] check          print JSON: window, candidates (new only), seen Slack ids, gaps
  gate.py [flags] state          print the state file (or an empty state)
  gate.py [flags] commit FILE    merge ids from FILE (JSON list, or - for stdin) into state.json
                                 add --no-advance to keep last_run where it is (a source failed)
The only write is <state-dir>/state.json, and only by `commit`.

Config values arrive as flags (scripts never parse .vault-skills.yaml):
  --vault PATH          vault root (default: $VAULT_ROOT, else search upward)
  --scratch DIR         folders.scratch, vault-relative (default Local); state lives in <it>/heartbeat/
  --state-dir PATH      override the state folder entirely
  --jira-site SITE      integrations.jira.site, used to build issue links (links are null without it)
  --me NAME             a display name of the owner, to skip their own Jira comments (repeatable)
  --mailbox NAME        a mail folder scanned for mail from people (repeatable; default Inbox)
  --alert-mailbox NAME  optional folder scanned only for --alert-pattern
  --alert-pattern RE    regex matched against sender and subject in --alert-mailbox
  --workday-end HH:MM   first-run / overnight window starts at the previous workday's end (default 17:00)
  --no-jira, --no-mail, --no-calendar   skip a source (it is reported under gaps)
Mail and calendar go through ../mail-calendar/mail_calendar.py, which reads its MAILCAL_* environment.
"""
import argparse
import datetime as dt
import json
import os
import re
import subprocess
import sys
from pathlib import Path

NOW = dt.datetime.now().astimezone()
MC = ["python3", "-I", str(Path(__file__).resolve().parent.parent / "mail-calendar" / "mail_calendar.py")]


def find_vault():
    """$VAULT_ROOT, else the nearest parent holding .vault-skills.yaml, else one holding .obsidian."""
    if os.environ.get("VAULT_ROOT"):
        return Path(os.environ["VAULT_ROOT"])
    here = Path.cwd().resolve()
    for marker in (".vault-skills.yaml", ".obsidian"):
        for cur in (here, *here.parents):
            if (cur / marker).exists():
                return cur
    return here


def run(cmd):
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=90)
    if r.returncode:
        raise RuntimeError((r.stderr or r.stdout).strip()[:200])
    return json.loads(r.stdout)


def load_state(path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {"last_run": None, "seen": {}}


def window_start(state, workday_end):
    lr = state.get("last_run")
    if lr:
        t = dt.datetime.fromisoformat(lr)
        if NOW - t < dt.timedelta(hours=12):
            return t - dt.timedelta(minutes=5)
    # first run, or a night/weekend gap: the previous workday's end
    d = NOW.date() - dt.timedelta(days=1)
    while d.weekday() >= 5:
        d -= dt.timedelta(days=1)
    return dt.datetime.combine(d, workday_end, NOW.tzinfo)


def text_of(n):
    if isinstance(n, dict):
        return n.get("text", "") + "".join(text_of(x) for x in n.get("content", []))
    return ""


def jira(args, start, seen, gaps):
    out = []
    url = (lambda k: f"https://{args.jira_site}/browse/{k}") if args.jira_site else (lambda k: None)
    me = {n.lower() for n in args.me}
    since = f"{start:%Y/%m/%d %H:%M}"
    q = f'assignee = currentUser() AND statusCategory != Done AND updated >= "{since}"'
    q2 = f'assignee CHANGED TO currentUser() AFTER "{since}"'
    try:
        issues = {i["key"]: i for i in run(["acli", "jira", "workitem", "search", "--jql", q,
                                            "--fields", "key,summary,status", "--json"])}
        assigned = {i["key"] for i in run(["acli", "jira", "workitem", "search", "--jql", q2,
                                           "--fields", "key", "--json"])}
        for k, i in issues.items():
            v = run(["acli", "jira", "workitem", "view", k, "--fields", "summary,status,comment", "--json"])
            cs = (v["fields"].get("comment") or {}).get("comments", [])
            c = cs[-1] if cs else None
            cid = f"{k}#{c['id'] if c else 'assigned'}"
            if cid in seen:
                continue
            author = c["author"]["displayName"] if c else ""
            if c and author.lower() not in me and "automation" not in author.lower() \
                    and dt.datetime.fromisoformat(c["created"].replace("Z", "+00:00")) >= start:
                out.append({"id": cid, "source": "jira", "key": k, "summary": i["fields"]["summary"],
                            "status": i["fields"]["status"]["name"], "by": author,
                            "comment": text_of(c["body"])[:400], "url": url(k)})
            elif k in assigned:
                out.append({"id": cid, "source": "jira", "key": k, "summary": i["fields"]["summary"],
                            "note": "newly assigned to the owner", "url": url(k)})
    except Exception as e:
        gaps.append(f"jira: {e}")
    return out


def mail(args, start, seen, gaps):
    out = []
    boxes = [(b, 40, None) for b in (args.mailbox or ["Inbox"])]
    if args.alert_mailbox and args.alert_pattern:
        boxes.append((args.alert_mailbox, 20, re.compile(args.alert_pattern, re.I)))
    for box, limit, pattern in boxes:
        try:
            d = run(MC + ["mail", "--mailbox", box, "--unread", "--since", f"{start:%Y-%m-%d}", "--limit", str(limit)])
        except Exception as e:
            gaps.append(f"mail {box}: {e}")
            continue
        for m in d["messages"]:
            if dt.datetime.fromisoformat(m["received"]) < start or f"mail:{m['message_id']}" in seen:
                continue
            if pattern and not pattern.search(f"{m['from']} {m['subject']}"):
                continue
            out.append({"id": f"mail:{m['message_id']}", "source": "mail", "mailbox": box, "from": m["from"],
                        "subject": m["subject"], "flagged": m["flagged"], "received": m["received"],
                        "url": m.get("outlook_link")})
    return out


def meetings(seen, gaps):
    out = []
    try:
        ms = run(MC + ["meetings", "--day", "today", "--days", "3"])["meetings"]
    except Exception as e:
        gaps.append(f"calendar: {e}")
        return out
    for m in ms:
        s = dt.datetime.fromisoformat(m["start"])
        mins = (s - NOW).total_seconds() / 60
        base = f"mtg:{m['event_id']}@{m['start']}"
        item = {"source": "calendar", "title": m["title"], "start": m["start"],
                "join_link": m.get("join_link"), "url": m.get("outlook_link")}
        if 0 <= mins <= 15 and m["my_response"] != "declined" and base + "#soon" not in seen:
            out.append({**item, "id": base + "#soon", "note": f"starts in {int(mins)} min"})
        if m["my_response"] in ("no response", "tentative") and 0 < mins <= 48 * 60 and base + "#rsvp" not in seen:
            out.append({**item, "id": base + "#rsvp", "note": f"awaiting an answer ({m['my_response']})"})
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--vault", default=None)
    ap.add_argument("--scratch", default="Local")
    ap.add_argument("--state-dir", default=None)
    ap.add_argument("--jira-site", default="")
    ap.add_argument("--me", action="append", default=[])
    ap.add_argument("--mailbox", action="append", default=[])
    ap.add_argument("--alert-mailbox", default="")
    ap.add_argument("--alert-pattern", default="")
    ap.add_argument("--workday-end", default="17:00", type=dt.time.fromisoformat)
    ap.add_argument("--no-jira", action="store_true")
    ap.add_argument("--no-mail", action="store_true")
    ap.add_argument("--no-calendar", action="store_true")
    ap.add_argument("cmd", choices=["check", "state", "commit"])
    ap.add_argument("file", nargs="?")
    ap.add_argument("--no-advance", action="store_true")
    args = ap.parse_args()

    vault = Path(args.vault) if args.vault else find_vault()
    state_dir = Path(args.state_dir) if args.state_dir else vault / args.scratch / "heartbeat"
    state_path = state_dir / "state.json"
    state = load_state(state_path)

    if args.cmd == "state":
        print(json.dumps(state, indent=1))
        return
    if args.cmd == "commit":
        if not args.file:
            sys.exit("commit needs FILE (a JSON list of ids, or - for stdin)")
        ids = json.load(sys.stdin if args.file == "-" else open(args.file, encoding="utf-8"))
        state.setdefault("seen", {})
        for i in ids:
            state["seen"].setdefault(i, NOW.isoformat(timespec="seconds"))
        cutoff = NOW - dt.timedelta(days=3)
        state["seen"] = {k: v for k, v in state["seen"].items() if dt.datetime.fromisoformat(v) > cutoff}
        if not args.no_advance:
            state["last_run"] = NOW.isoformat(timespec="seconds")
        state_dir.mkdir(parents=True, exist_ok=True)
        state_path.write_text(json.dumps(state, indent=1), encoding="utf-8")
        return

    seen = state.get("seen", {})
    start = window_start(state, args.workday_end)
    gaps = []
    cands = []
    for skip, name, fn in ((args.no_jira, "jira", lambda: jira(args, start, seen, gaps)),
                           (args.no_mail, "mail", lambda: mail(args, start, seen, gaps)),
                           (args.no_calendar, "calendar", lambda: meetings(seen, gaps))):
        if skip:
            gaps.append(f"{name}: skipped")
        else:
            cands += fn()
    print(json.dumps({"now": NOW.isoformat(timespec="seconds"),
                      "window_start": start.isoformat(timespec="seconds"),
                      "slack_after_day": (start - dt.timedelta(days=1)).strftime("%Y-%m-%d"),
                      "state_file": str(state_path),
                      "candidates": cands,
                      "seen_slack": [k for k in seen if k.startswith("slack:")],
                      "gaps": gaps}, indent=1))


if __name__ == "__main__":
    main()
