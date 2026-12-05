"""WhatsApp archive access and durable, user-authorized local jobs."""
import json
import os
import re
import sqlite3
import subprocess
import time
import uuid
from contextlib import closing, contextmanager
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent
STATE = Path(os.environ.get("WA_CODEX_STATE", Path.home() / ".local/state/whatsapp-codex"))
STORE = STATE / "whatsapp"
WACLI = ROOT / ".tools/wacli"
IST = ZoneInfo("Asia/Kolkata")
os.umask(0o077)


@contextmanager
def database():
    STATE.mkdir(parents=True, exist_ok=True, mode=0o700)
    with closing(sqlite3.connect(STATE / "assistant.db", timeout=15)) as db:
        db.row_factory = sqlite3.Row
        if db.execute("PRAGMA user_version").fetchone()[0] < 1:
            db.executescript("""
        BEGIN IMMEDIATE;
        CREATE TABLE IF NOT EXISTS rules (
          id INTEGER PRIMARY KEY, chat TEXT NOT NULL, instruction TEXT NOT NULL,
          cursor INTEGER NOT NULL, active INTEGER NOT NULL DEFAULT 1);
        CREATE TABLE IF NOT EXISTS jobs (
          id TEXT PRIMARY KEY, kind TEXT NOT NULL, chat TEXT NOT NULL DEFAULT '',
          body TEXT NOT NULL, due INTEGER NOT NULL, state TEXT NOT NULL DEFAULT 'pending',
          reply TEXT NOT NULL DEFAULT '', weekly INTEGER NOT NULL DEFAULT 0,
          rule INTEGER, source TEXT, result TEXT);
        CREATE INDEX IF NOT EXISTS pending_due ON jobs(state,due);
        CREATE TABLE IF NOT EXISTS usage(day TEXT PRIMARY KEY, calls INTEGER DEFAULT 0, bytes INTEGER DEFAULT 0);
        CREATE TABLE IF NOT EXISTS settings(name TEXT PRIMARY KEY,value TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS review(id INTEGER PRIMARY KEY,rule INTEGER,chat TEXT,source TEXT,reason TEXT,
          UNIQUE(rule,chat,source));
        CREATE TABLE IF NOT EXISTS pdf_cache(hash TEXT PRIMARY KEY,contents TEXT,used INTEGER);
        PRAGMA user_version=1;
        COMMIT;
        """)
        with db:
            yield db


def archive():
    path = STORE / "wacli.db"
    if not path.exists():
        raise ValueError("Pair WhatsApp first using the project's ./pair script.")
    db = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)
    db.row_factory = sqlite3.Row
    return closing(db)


def wa(*args, write=False):
    cmd = [str(WACLI), "--store", str(STORE), "--json", "--timeout", "40s"]
    if not write:
        cmd.append("--read-only")
    p = subprocess.run(cmd + list(args), capture_output=True, text=True, timeout=50)
    try:
        result = json.loads(p.stdout)
    except ValueError:
        raise RuntimeError("wacli returned no result. Check pairing and sync status.") from None
    if p.returncode or not result["success"]:
        raise RuntimeError(str(result.get("error") or "wacli command failed"))
    return result["data"]


def known_chat(chat):
    if not re.fullmatch(r"[0-9-]+@(g\.us|s\.whatsapp\.net|lid)", chat):
        raise ValueError("Use the exact chat JID returned by find_chat.")
    with archive() as db:
        if not db.execute("SELECT 1 FROM chats WHERE jid=?", (chat,)).fetchone():
            raise ValueError("Chat absent from the synced archive.")
    return chat


def timestamp(value):
    dt = datetime.fromisoformat(value)
    if dt.tzinfo is None:
        raise ValueError("Include a UTC offset in the date and time.")
    return int(dt.timestamp())


def new_job(kind, body, due, *, chat="", reply="", weekly=False, key=None):
    if not body.strip():
        raise ValueError("Text must be nonempty.")
    if kind == "send":
        known_chat(chat)
    job = str(uuid.UUID(key)) if key else str(uuid.uuid4())
    immediate = kind == "send" and due == 0
    fields = (kind, chat, body, int(time.time()) if immediate else due, reply, int(weekly))
    with database() as db:
        db.execute("""INSERT INTO jobs(id,kind,chat,body,due,reply,weekly)
                      VALUES(?,?,?,?,?,?,?) ON CONFLICT(id) DO NOTHING""", (job, *fields))
        saved = db.execute("SELECT kind,chat,body,due,reply,weekly FROM jobs WHERE id=?", (job,)).fetchone()
        expected = (*fields[:3], saved["due"], *fields[4:]) if immediate else fields
        if tuple(saved) != expected:
            raise ValueError("Request ID already belongs to a different job.")
    return job


def deliver(job):
    with database() as db:
        row = db.execute("SELECT * FROM jobs WHERE id=?", (job,)).fetchone()
        if not row:
            raise ValueError("Unknown job.")
        now = int(time.time())
        if row["state"] != "pending" or row["due"] > now:
            return dict(row)
        if row["kind"] == "send" and row["due"] and now - row["due"] > 90:
            db.execute("UPDATE jobs SET state='overdue' WHERE id=? AND state='pending'", (job,))
            return {"id": job, "state": "overdue"}
        if not db.execute("""UPDATE jobs SET state='dispatching' WHERE id=?
                             AND state='pending' AND due=?""", (job, row["due"])).rowcount:
            return {"id": job, "state": "already claimed"}
    try:
        if row["kind"] == "send":
            args = ["send", "text", "--to", row["chat"], "--message", row["body"]]
            if row["reply"]:
                args.extend(["--reply-to", row["reply"]])
            result = wa(*args, write=True)
        else:
            subprocess.run(["notify-send", "--app-name=WhatsApp Codex", "--", "WhatsApp reminder",
                            row["body"]], check=True, timeout=10)
            result = "Desktop notification accepted"
        status = "sent" if row["kind"] == "send" else "notified"
    except (OSError, subprocess.SubprocessError, RuntimeError) as err:
        result = str(err)
        status = "uncertain" if row["kind"] == "send" else "pending"
        if row["kind"] == "send":
            # Identical text can be sent separately. Present candidates, never infer a receipt.
            try:
                with archive() as src:
                    matches = src.execute("""SELECT msg_id,ts FROM messages WHERE chat_jid=?
                        AND from_me=1 AND text=? AND ts BETWEEN ? AND ? ORDER BY ts DESC LIMIT 5""",
                        (row["chat"], row["body"], now - 5, int(time.time()) + 5)).fetchall()
                result = {"error": result, "possible_archive_matches": [dict(r) for r in matches]}
            except (sqlite3.Error, ValueError):
                pass
    with database() as db:
        next_due = row["due"]
        if row["weekly"] and status == "sent":
            status = "pending"
            next_due += 7 * 86400
        db.execute("UPDATE jobs SET state=?,result=?,due=? WHERE id=?",
                   (status, json.dumps(result), next_due, job))
    return {"id": job, "state": status, "result": result}


def due_jobs():
    with database() as db:
        jobs = db.execute("SELECT id FROM jobs WHERE state='pending' AND due<=? ORDER BY due",
                          (int(time.time()),)).fetchall()
    for row in jobs:
        deliver(row["id"])
