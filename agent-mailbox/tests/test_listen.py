import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
MAILBOX = ROOT / "mailbox.py"
LISTEN = ROOT / "listen.py"
MB = ROOT / ("mb.cmd" if os.name == "nt" else "mb")


class ListenTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.directory = Path(self.temp.name)
        self.db = self.directory / "mail.sqlite3"
        self.out = self.directory / "deliveries.jsonl"
        self.claude_key = self.register("claude")
        self.council_key = self.register("codex-council")
        self.key_file = self.directory / "claude.key"
        self.key_file.write_text(self.claude_key + "\n", encoding="utf-8")
        self.key_file.chmod(0o600)

    def clean_env(self):
        env = os.environ.copy()
        for k in ("AGENT_MAILBOX_KEY", "AGENT_MAILBOX_DIR", "AGENT_MAILBOX_DB"):
            env.pop(k, None)
        return env

    def command(self, script, *args):
        return subprocess.run(
            [sys.executable, str(script), *map(str, args)],
            text=True, capture_output=True, check=False, env=self.clean_env(),
        )

    def register(self, name):
        result = self.command(MAILBOX, "--db", self.db, "register", "--name", name)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)["key"]

    def send(self, recipient, body):
        result = self.command(MAILBOX, "--db", self.db, "send", "--key",
                              self.council_key, "--to", recipient, body)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def listen(self, *extra):
        return self.command(LISTEN, "--db", self.db, "--key-file", self.key_file,
                            "--out", self.out, "--poll", "0.01", *extra)

    def test_wait_journals_and_prints_each_delivery_without_key(self):
        sent = self.send("claude", "setup handoff")
        result = self.listen("--timeout", "0.2")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn(self.claude_key, result.stdout + result.stderr)
        printed = json.loads(result.stdout.splitlines()[0])
        journaled = json.loads(self.out.read_text().splitlines()[0])
        self.assertEqual(printed["id"], sent["id"])
        self.assertEqual(journaled["body"], "setup handoff")
        again = self.listen("--timeout", "0.03")
        self.assertEqual(again.returncode, 0, again.stderr)
        self.assertEqual(len(self.out.read_text().splitlines()), 1)

    def test_dir_mode_and_mb_listen(self):
        mb_dir = self.directory / "dir-listen"
        env = self.clean_env()
        self.assertEqual(
            subprocess.run([str(MB), "--dir", str(mb_dir), "register", "claude"],
                           text=True, capture_output=True, env=env).returncode, 0
        )
        self.assertEqual(
            subprocess.run([str(MB), "--dir", str(mb_dir), "register", "grok"],
                           text=True, capture_output=True, env=env).returncode, 0
        )
        self.assertEqual(
            subprocess.run([str(MB), "--dir", str(mb_dir), "claude", "send", "--to", "grok", "from claude"],
                           text=True, capture_output=True, env=env).returncode, 0
        )
        res = subprocess.run(
            [str(MB), "--dir", str(mb_dir), "grok", "listen", "--timeout", "0.15", "--poll", "0.01"],
            text=True, capture_output=True, env=env,
        )
        self.assertEqual(res.returncode, 0, res.stderr)
        printed = json.loads(res.stdout.splitlines()[0])
        self.assertEqual(printed["body"], "from claude")
        journal = mb_dir / "grok-listener.jsonl"
        self.assertTrue(journal.is_file())
        self.assertEqual(json.loads(journal.read_text().splitlines()[0])["id"], printed["id"])

    def test_forwards_only_prefixed_messages_after_journaling(self):
        self.send("claude", "setup question: do not relay")
        selected = self.send("claude", "COUNCIL Round 1: review now")
        result = self.listen("--timeout", "0.2", "--forward-to", "codex-council",
                             "--forward-prefix", "COUNCIL")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(len(self.out.read_text().splitlines()), 2)
        received = self.command(MAILBOX, "--db", self.db, "receive", "--key",
                                self.council_key, "--limit", "10")
        self.assertEqual(received.returncode, 0, received.stderr)
        envelope = json.loads(json.loads(received.stdout)[0]["body"])
        self.assertEqual(envelope["type"], "agent-mailbox-forward")
        self.assertEqual(envelope["message"]["id"], selected["id"])
        self.assertEqual(envelope["message"]["body"], "COUNCIL Round 1: review now")

    def test_timeout_and_private_key_permissions(self):
        result = self.listen("--timeout", "0.03")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(self.out.exists())
        self.assertEqual(self.out.read_text(), "")
        if os.name == "posix":
            self.key_file.chmod(0o644)
            rejected = self.listen("--timeout", "0.03")
            self.assertEqual(rejected.returncode, 1)
            self.assertIn("permissions are too broad", rejected.stderr)

    def test_journal_survives_forward_failure_for_recovery(self):
        self.send("claude", "COUNCIL relay this")
        db = sqlite3.connect(self.db)
        try:
            db.execute("""CREATE TRIGGER fail_relay BEFORE INSERT ON messages
                          WHEN NEW.recipient = 'codex-council'
                          BEGIN SELECT RAISE(ABORT, 'simulated relay outage'); END""")
        finally:
            db.close()
        result = self.listen("--timeout", "0.1", "--forward-to", "codex-council",
                             "--forward-prefix", "COUNCIL")
        self.assertEqual(result.returncode, 1)
        records = [json.loads(line) for line in self.out.read_text().splitlines()]
        self.assertEqual(len(records), 1)
        self.assertIn("recover from", result.stderr)
        history = self.command(MAILBOX, "--db", self.db, "history", "--key",
                               self.claude_key)
        self.assertEqual(history.returncode, 0, history.stderr)
        self.assertTrue(any(item["id"] == records[0]["id"]
                            for item in json.loads(history.stdout)))


if __name__ == "__main__":
    unittest.main()
