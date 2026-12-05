"""Exercise real wacli local reads and the MCP transport; outbound side effects are mocked."""
import asyncio
import os
import subprocess
import sys
import tempfile
import time
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch
import sqlite3

import bridge
import server
import watcher
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

CHAT = "1234567@s.whatsapp.net"


class Workflow(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state = Path(tmp.name)
        store = self.state / "whatsapp"
        for obj, key, value in [(bridge, "STATE", self.state), (bridge, "STORE", store),
                                (server, "STORE", store)]:
            patcher = patch.object(obj, key, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        subprocess.run([bridge.WACLI, "--store", store, "--json", "doctor"], capture_output=True, check=True)
        self.src = sqlite3.connect(store / "wacli.db")
        self.addCleanup(self.src.close)
        self.src.execute("INSERT INTO chats(jid,kind,name) VALUES(?,'dm','Example Contact')", (CHAT,))
        self.add_msg("first", "Meet at the library")

    def add_msg(self, mid, body):
        self.src.execute("""INSERT INTO messages(chat_jid,msg_id,ts,from_me,text,display_text)
                            VALUES(?,?,?,0,?,?)""", (CHAT, mid, int(time.time()), body, body))
        self.src.commit()

    def test_search_and_transport(self):
        async def run():
            params = StdioServerParameters(command=sys.executable, args=[str(bridge.ROOT / "server.py")],
                                           env={**os.environ, "WA_CODEX_STATE": str(self.state)})
            async with stdio_client(params) as (reader, writer), ClientSession(reader, writer) as session:
                await session.initialize()
                self.assertIn("send_message", [t.name for t in (await session.list_tools()).tools])
                for name, args, expected in [
                    ("find_chat", {"query":"Example"}, CHAT),
                    ("search_messages", {"query":"library","chat":CHAT}, "library"),
                    ("read_context", {"chat":CHAT,"message_id":"first"}, "library"),
                    ("sync_status", {"chat":CHAT}, "oldest_utc")]:
                    result = await session.call_tool(name, args)
                    self.assertFalse(result.isError, result)
                    self.assertIn(expected, str(result.content))
        asyncio.run(run())

    def test_send_once_and_overdue(self):
        key = str(uuid.uuid4())
        with patch.object(bridge, "wa", return_value={"id": "receipt"}) as send:
            for _ in range(2):
                self.assertEqual(server.send_message(CHAT, "Hello", key, "first")["state"], "sent")
            send.assert_called_once_with("send","text","--to",CHAT,"--message","Hello","--reply-to","first",write=True)
            stale = bridge.new_job("send","Expired",int(time.time())-180,chat=CHAT)
            self.assertEqual(bridge.deliver(stale)["state"], "overdue")
            send.assert_called_once()

    def test_watch_correction_restart_and_cancel(self):
        rule = server.watch_chat(CHAT, "Remind me of due dates")
        server.background_budget(3)
        def scan(op, mid, target=""):
            self.add_msg(mid, "Updated deadline")
            watcher.process_chat(server.list_watches(), lambda _: [
                dict(rule_id=rule, action=op, source=mid, existing_id=target, body="Turn in report",
                     notify_at="2026-12-15T19:00:00+05:30")])
        scan("create", "a")
        job = server.list_jobs()[0]["id"]
        scan("update", "b", job)
        watcher.process_chat(server.list_watches(), lambda _: self.fail("Reprocessed message"))
        self.assertEqual([(r["id"],r["source"]) for r in server.list_jobs()], [(job,"b")])
        scan("cancel","c",job)
        self.assertEqual(server.list_jobs()[0]["state"],"cancelled")
        self.assertTrue(server.change_watch(rule,"remove")["changed"])

    def test_shared_watch_and_zero_budget(self):
        server.watch_chat(CHAT, "remind me about homework")
        server.watch_chat(CHAT, "watch deadlines")
        self.add_msg("vote","Poll vote")
        unexpected = lambda _: self.fail("unexpected classifier invocation")
        watcher.process_chat(server.list_watches(), unexpected)
        self.assertFalse(watcher.brief()["review"])
        self.add_msg("notice","Bring the assignment")
        watcher.process_chat(server.list_watches(), unexpected)
        self.assertEqual(len(watcher.brief()["review"]),2)
        server.background_budget(1)
        self.add_msg("next","Submission moved")
        with patch.object(watcher, "classify", return_value=[]) as classifier:
            watcher.process_chat(server.list_watches(),classifier)
            classifier.assert_called_once()
            self.assertEqual(len(classifier.call_args.args[0]["rules"]),2)
        self.add_msg("again","Location changed")
        watcher.process_chat(server.list_watches(),unexpected)
        self.assertEqual(watcher.brief()["usage"][0]["calls"],1)

    def test_local_reminder_and_revision(self):
        server.watch_chat(CHAT,"Schedule my explicitly timestamped reminders")
        self.add_msg("exam","remind me 2099-12-11 09:00 WP practical")
        self.src.execute("UPDATE messages SET from_me=1 WHERE msg_id='exam'")
        self.src.commit()
        watcher.process_chat(server.list_watches(),lambda _: self.fail("unexpected model call"))
        watcher.check_saved_sources()
        self.assertEqual(server.list_jobs()[0]["state"],"pending")
        self.src.execute("UPDATE messages SET edited=1,edited_ts=123,text='Revised' WHERE msg_id='exam'")
        self.src.commit()
        watcher.check_saved_sources()
        self.assertEqual(server.list_jobs()[0]["state"],"review")

    def test_repeated_and_revised_notes(self):
        from evidence import lookup
        self.add_msg("copy","Meet at the library")
        self.add_msg("revision","Meet at the library at 5")
        result = lookup("library")
        self.assertEqual(len(result["matches"]),2)
        self.assertEqual(result["metrics"]["duplicate_copies"],1)

    def test_delivery(self):
        job = bridge.new_job("notify","Private reminder",int(time.time())-1)
        with patch.object(bridge.subprocess, "run") as notify:
            bridge.due_jobs()
            bridge.due_jobs()
            self.assertEqual(notify.call_count, 1)
            self.assertEqual(bridge.deliver(job)["state"],"notified")

if __name__ == "__main__":
    unittest.main()
