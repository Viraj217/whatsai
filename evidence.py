"""Compact archive reads. Cross-chat copies keep their individual citations."""
import hashlib
import re
import sqlite3
import subprocess
import time
from pathlib import Path

import bridge


def pdf_text(row):
    path = Path(row["local_path"] or "")
    if not path.is_file() or not path.resolve().is_relative_to((bridge.STORE / "media").resolve()):
        return "", "download required"
    if path.stat().st_size > 24 * 1024**2:
        return "", "use page viewer"
    with path.open("rb") as stream:
        key = hashlib.file_digest(stream, "sha256").hexdigest()
    with bridge.database() as db:
        cached = db.execute("SELECT contents FROM pdf_cache WHERE hash=?", (key,)).fetchone()
        if cached:
            db.execute("UPDATE pdf_cache SET used=unixepoch() WHERE hash=?", (key,))
            return cached[0], "hit"
    try:
        result = subprocess.run(["pdftotext", "-layout", str(path), "-"], capture_output=True, timeout=15)
    except subprocess.TimeoutExpired:
        return "", "use page viewer"
    if result.returncode:
        return "", "use page viewer"
    content = result.stdout.decode(errors="replace")[:400000]
    with bridge.database() as db:
        db.execute("INSERT OR REPLACE INTO pdf_cache VALUES(?,?,unixepoch())", (key, content))
        db.execute("DELETE FROM pdf_cache WHERE hash IN (SELECT hash FROM pdf_cache ORDER BY used DESC LIMIT -1 OFFSET 32)")
    return content, "miss"


def lookup(query, days=30, chat="", attachment="", page_term=""):
    started = time.perf_counter()
    if not query.strip() or not 1 <= days <= 3660:
        raise ValueError("Provide search words and a window of 1 to 3660 days.")
    with bridge.database() as config:
        aliases = {r[0][6:]:r[1] for r in config.execute("SELECT name,value FROM settings WHERE name LIKE 'alias:%'")}
    chat = aliases.get(chat.casefold(),chat)
    alternate = aliases.get(query.casefold())
    tokens = re.findall(r"\w+", query)[:12]
    expression = " AND ".join('"'+t+'"' for t in tokens)
    if alternate and expression:
        expression += ' OR "' + alternate.replace('"','""') + '"'
    conditions = ["revoked=0", "deleted_for_me=0", "ts>=?"]
    params = [int(time.time()) - days*86400]
    if chat:
        conditions.append("chat_jid=?")
        params.append(chat)
    where = " AND ".join(conditions)
    sql = "SELECT chat_jid,chat_name,msg_id,ts,text,display_text,filename,local_path FROM messages WHERE " + where
    with bridge.archive() as db:
        rows = []
        if tokens:
            try:
                rows = db.execute(sql+" AND rowid IN (SELECT rowid FROM messages_fts WHERE messages_fts MATCH ?) ORDER BY ts DESC LIMIT 80",
                                  [*params, expression]).fetchall()
            except sqlite3.OperationalError as err:
                if "no such" not in str(err):
                    raise
        if not rows:
            rows = db.execute(sql+" AND instr(lower(coalesce(text,'')||' '||coalesce(filename,'')),lower(?))>0 ORDER BY ts DESC LIMIT 80",
                              [*params,query]).fetchall()
        docs = db.execute(sql+" AND instr(lower(filename),lower(?))>0 AND lower(filename) LIKE '%.pdf' ORDER BY ts DESC LIMIT 8",
                          [*params,attachment]).fetchall() if attachment else []
    groups = {}
    for row in rows:
        body = row["text"] or row["display_text"] or row["filename"] or ""
        key = " ".join(body.split())
        item = groups.setdefault(key, {"excerpt":body[:1700], "sources":[]})
        item["sources"].append({"chat":row["chat_jid"],"name":row["chat_name"],"id":row["msg_id"],"ts":row["ts"]})
    documents = []
    for row in docs:
        content, status = pdf_text(row)
        lines = content.splitlines()
        term = page_term.strip() or query
        hits = [i for i,line in enumerate(lines) if term.casefold() in line.casefold()]
        documents.append({"filename":row["filename"],"chat":row["chat_jid"],"id":row["msg_id"],"cache":status,
                          "extracts":["\n".join(lines[max(0,i-2):i+5])[:1500] for i in hits[:3]]})
        if content:
            break
    return {"confirmed_batch":aliases.get("batch"),"matches":list(groups.values())[:8],"documents":documents,"metrics":{
        "matched_rows_examined":len(rows),"duplicate_copies":len(rows)-len(groups),
        "elapsed_ms":round((time.perf_counter()-started)*1000,1),"background_model_calls":0}}
