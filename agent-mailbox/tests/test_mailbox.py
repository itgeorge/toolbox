import concurrent.futures
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import sqlite3
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "mailbox.py"
MB = ROOT / ("mb.cmd" if os.name == "nt" else "mb")
spec = importlib.util.spec_from_file_location("agent_mailbox", SCRIPT)
mailbox = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mailbox)


class MailboxTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "nested" / "mail.sqlite3"
        self.db = mailbox.connect(self.path)
        self.addCleanup(self.db.close)
        self.claude_key = self.register("claude")
        self.codex_key = self.register("codex")

    def clean_env(self, extra=None):
        process_env = os.environ.copy()
        for k in ("AGENT_MAILBOX_KEY", "AGENT_MAILBOX_DIR", "AGENT_MAILBOX_DB"):
            process_env.pop(k, None)
        if extra:
            process_env.update(extra)
        return process_env

    def cli(self, *args, stdin=None, env=None):
        # URL-safe generated keys may begin with '-', so use argparse's
        # assignment syntax for every CLI fixture key value.
        normalized = []
        index = 0
        while index < len(args):
            if args[index] == "--key" and index + 1 < len(args):
                normalized.append("--key=" + args[index + 1])
                index += 2
            else:
                normalized.append(args[index])
                index += 1
        return subprocess.run(
            [sys.executable, str(SCRIPT), "--db", str(self.path), *normalized],
            input=stdin, text=True, capture_output=True, timeout=10, env=self.clean_env(env),
        )

    def register(self, account):
        result = self.cli("register", "--name", account)
        self.assertEqual(result.returncode, 0, result.stderr)
        data = json.loads(result.stdout)
        self.assertEqual(data["name"], account)
        self.assertEqual(len(data["key"]), 43)
        return data["key"]

    def test_requires_dir_or_db(self):
        result = subprocess.run(
            [sys.executable, str(SCRIPT), "register", "--name", "orphan"],
            text=True, capture_output=True, timeout=10, env=self.clean_env(),
        )
        self.assertEqual(result.returncode, 2)
        self.assertIn("--dir", result.stderr)

    def test_routing_order_and_persistence(self):
        first = mailbox.send(self.db, "claude", "codex", "first")
        mailbox.send(self.db, "codex", "claude", "reply")
        second = mailbox.send(self.db, "claude", "codex", "second")
        received = mailbox.receive(self.db, "codex")
        self.assertEqual([m["id"] for m in received], [first["id"]])
        self.assertIsNotNone(received[0]["received_at"])
        reopened = mailbox.connect(self.path)
        try:
            self.assertEqual(mailbox.receive(reopened, "codex")[0]["id"], second["id"])
            self.assertEqual(mailbox.receive(reopened, "codex"), [])
            self.assertEqual(mailbox.receive(reopened, "claude")[0]["body"], "reply")
            self.assertEqual(reopened.execute("SELECT COUNT(*) FROM messages").fetchone()[0], 3)
        finally:
            reopened.close()

    def test_wait_timeout(self):
        start = time.monotonic()
        self.assertEqual(mailbox.wait(self.db, "codex", timeout=0.05, poll=0.01), [])
        self.assertGreaterEqual(time.monotonic() - start, 0.05)

    def test_wait_receives_later_message(self):
        def delayed_send():
            time.sleep(0.05)
            db = mailbox.connect(self.path)
            try:
                mailbox.send(db, "claude", "codex", "ready")
            finally:
                db.close()
        thread = threading.Thread(target=delayed_send)
        thread.start()
        try:
            self.assertEqual(mailbox.wait(self.db, "codex", timeout=2, poll=0.01)[0]["body"], "ready")
        finally:
            thread.join()

    def test_concurrent_senders_and_receivers(self):
        def writer(i):
            db = mailbox.connect(self.path)
            try:
                return mailbox.send(db, "claude", "codex", str(i))["id"]
            finally:
                db.close()
        def reader(_):
            db = mailbox.connect(self.path)
            try:
                return mailbox.receive(db, "codex", limit=3)
            finally:
                db.close()
        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
            sent = list(pool.map(writer, range(24)))
            received = [m["id"] for batch in pool.map(reader, range(16)) for m in batch]
        self.assertEqual(len(received), len(set(received)))
        self.assertEqual(set(sent), set(received))

    def test_cli_register_once_duplicate_and_hash_storage(self):
        generated = self.cli("register", "--name", "kimi", env={"AGENT_MAILBOX_KEY": self.claude_key})
        self.assertEqual(generated.returncode, 0, generated.stderr)
        key = json.loads(generated.stdout)["key"]
        duplicate = self.cli("register", "--name", "kimi")
        self.assertNotEqual(duplicate.returncode, 0)
        self.assertIn("already registered", duplicate.stderr)
        self.assertNotIn(key, duplicate.stderr)
        stored = self.db.execute("SELECT key_hash FROM accounts WHERE name = 'kimi'").fetchone()[0]
        self.assertEqual(stored, hashlib.sha256(key.encode()).hexdigest())
        self.assertNotEqual(stored, key)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM accounts WHERE name='kimi'").fetchone()[0], 1)

    def test_dir_mode_register_and_key_file_security(self):
        mb_dir = Path(self.temp.name) / "project-mailbox"
        reg = subprocess.run(
            [sys.executable, str(SCRIPT), "--dir", str(mb_dir), "register", "--name", "alice"],
            text=True, capture_output=True, timeout=10, env=self.clean_env(),
        )
        self.assertEqual(reg.returncode, 0, reg.stderr)
        data = json.loads(reg.stdout)
        self.assertEqual(data["name"], "alice")
        self.assertNotIn("key", data)
        key_file = Path(data["key_file"])
        self.assertEqual(key_file, mb_dir / "keys" / "alice.key")
        if os.name == "posix":
            self.assertEqual(stat.S_IMODE(key_file.stat().st_mode), 0o600)
            self.assertEqual(stat.S_IMODE(key_file.parent.stat().st_mode), 0o700)
        secret = key_file.read_text(encoding="utf-8").strip()
        self.assertNotIn(secret, reg.stdout + reg.stderr)

        # Existing key file is rejected BEFORE inserting into SQLite.
        existing = mb_dir / "keys" / "bob.key"
        existing.write_text("stale\n", encoding="utf-8")
        existing.chmod(0o600)
        clash = subprocess.run(
            [sys.executable, str(SCRIPT), "--dir", str(mb_dir), "register", "--name", "bob"],
            text=True, capture_output=True, timeout=10, env=self.clean_env(),
        )
        self.assertNotEqual(clash.returncode, 0)
        self.assertIn("already exists", clash.stderr)
        check_db = mailbox.connect(mb_dir / "mailbox.sqlite3")
        try:
            self.assertIsNone(check_db.execute("SELECT 1 FROM accounts WHERE name = 'bob'").fetchone())
        finally:
            check_db.close()

        # Broad key file permissions are rejected on POSIX.
        if os.name == "posix":
            key_file.chmod(0o644)
            bad_perm = subprocess.run(
                [sys.executable, str(SCRIPT), "--dir", str(mb_dir), "inbox", "--as", "alice"],
                text=True, capture_output=True, timeout=10, env=self.clean_env(),
            )
            self.assertNotEqual(bad_perm.returncode, 0)
            self.assertIn("permissions are too broad", bad_perm.stderr)
            key_file.chmod(0o600)

        # Explicit --key-file works too.
        ok = subprocess.run(
            [sys.executable, str(SCRIPT), "--db", str(mb_dir / "mailbox.sqlite3"),
             "inbox", "--key-file", str(key_file)],
            text=True, capture_output=True, timeout=10, env=self.clean_env(),
        )
        self.assertEqual(ok.returncode, 0, ok.stderr)
        self.assertEqual(json.loads(ok.stdout), [])

    def test_watch_json_timeout_and_delivery(self):
        empty = self.cli("watch-json", "--key", self.codex_key, "--timeout", "0.02", "--poll", "0.01")
        self.assertEqual(empty.returncode, 0, empty.stderr)
        self.assertEqual(json.loads(empty.stdout), {"triggered": False, "key": "mailbox:codex"})

        sent = self.cli("send", "--key", self.claude_key, "--to", "codex", "ping from claude")
        msg_id = json.loads(sent.stdout)["id"]
        got = self.cli("watch-json", "--key", self.codex_key, "--timeout", "0.2", "--poll", "0.01")
        self.assertEqual(got.returncode, 0, got.stderr)
        sample = json.loads(got.stdout)
        self.assertTrue(sample["triggered"])
        self.assertEqual(sample["key"], f"mailbox:codex:{msg_id}")
        decoded = json.loads(sample["message"])
        self.assertEqual(decoded[0]["body"], "ping from claude")

        bad_auth = self.cli("watch-json", "--key", "wrong", "--timeout", "0.02")
        self.assertNotEqual(bad_auth.returncode, 0)

    def test_mb_wrapper_end_to_end(self):
        mb_dir = Path(self.temp.name) / "mb-test"
        env = self.clean_env()

        def run_mb(*args, stdin=None, extra_env=None):
            e = dict(env)
            if extra_env:
                e.update(extra_env)
            return subprocess.run(
                [str(MB), *args],
                input=stdin, text=True, capture_output=True, timeout=10, env=e,
            )

        r1 = run_mb("--dir", str(mb_dir), "register", "claude")
        r2 = run_mb("--dir", str(mb_dir), "register", "gemini")
        self.assertEqual(r1.returncode, 0, r1.stderr)
        self.assertEqual(r2.returncode, 0, r2.stderr)

        sent = run_mb("--dir", str(mb_dir), "claude", "send", "--to", "gemini", stdin="[task] START\n")
        self.assertEqual(sent.returncode, 0, sent.stderr)
        msg_id = json.loads(sent.stdout)["id"]

        # Test AGENT_MAILBOX_DIR without --dir flag.
        got = run_mb("gemini", "wait", "--timeout", "0.2", "--poll", "0.01",
                     extra_env={"AGENT_MAILBOX_DIR": str(mb_dir)})
        self.assertEqual(got.returncode, 0, got.stderr)
        self.assertEqual(json.loads(got.stdout)[0]["id"], msg_id)

        empty_watch = run_mb("--dir", str(mb_dir), "gemini", "watch-json", "--timeout", "0.02", "--poll", "0.01")
        self.assertEqual(empty_watch.returncode, 0, empty_watch.stderr)
        self.assertFalse(json.loads(empty_watch.stdout)["triggered"])

    def test_legacy_database_migration_preserves_messages(self):
        legacy = Path(self.temp.name) / "legacy.sqlite3"
        old = sqlite3.connect(legacy)
        old.execute("CREATE TABLE messages (id INTEGER PRIMARY KEY AUTOINCREMENT, sender TEXT NOT NULL, recipient TEXT NOT NULL, body TEXT NOT NULL, sent_at TEXT NOT NULL, received_at TEXT)")
        old.execute("INSERT INTO messages(sender, recipient, body, sent_at) VALUES ('old', 'new', 'preserve me', 'yesterday')")
        old.commit()
        old.close()
        result = subprocess.run(
            [sys.executable, str(SCRIPT), "--db", str(legacy), "register", "--name", "new"],
            text=True, capture_output=True, timeout=10, env=self.clean_env(),
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        migrated = mailbox.connect(legacy)
        try:
            self.assertEqual(migrated.execute("SELECT body FROM messages").fetchone()[0], "preserve me")
            self.assertEqual(migrated.execute("SELECT COUNT(*) FROM accounts").fetchone()[0], 1)
        finally:
            migrated.close()

    def test_concurrent_same_name_registration_exactly_one_wins(self):
        def register_once():
            return self.cli("register", "--name", "race")
        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(lambda _: register_once(), range(8)))
        successes = [r for r in results if r.returncode == 0]
        self.assertEqual(len(successes), 1, [r.stderr for r in results])
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM accounts WHERE name='race'").fetchone()[0], 1)

    def test_cli_key_required_and_env_key_supported(self):
        for command in (("send", "--to", "codex", "hello"), ("receive",), ("wait",), ("inbox",), ("history",), ("list",)):
            result = self.cli(*command)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("key required", result.stderr)
        secret = "not-a-valid-key-and-never-echo"
        result = self.cli("inbox", "--key", secret)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("invalid authentication key", result.stderr)
        self.assertNotIn(secret, result.stderr)
        sent = self.cli("send", "--to", "codex", "via env", env={"AGENT_MAILBOX_KEY": self.claude_key})
        self.assertEqual(sent.returncode, 0, sent.stderr)
        received = self.cli("receive", "--key", self.codex_key)
        self.assertEqual(json.loads(received.stdout)[0]["body"], "via env")

    def test_leading_dash_key_value_is_parsed_as_a_key(self):
        result = self.cli("list", "--key=-invalid")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("invalid authentication key", result.stderr)
        self.assertNotIn("expected one argument", result.stderr)

    def test_authenticated_list_reports_registered_activity_without_side_effects(self):
        self.db.execute(
            "INSERT INTO messages(sender, recipient, body, sent_at) VALUES (?, ?, ?, ?)",
            ("outside", "aardvark", "queued", "2025-01-01T00:00:00+00:00"),
        )
        aardvark_key = self.register("aardvark")
        self.db.execute(
            "INSERT INTO messages(sender, recipient, body, sent_at, received_at) VALUES (?, ?, ?, ?, ?)",
            ("claude", "codex", "read incoming", "2025-01-02T00:00:00+00:00", "2025-01-03T00:00:00+00:00"),
        )
        self.db.execute(
            "INSERT INTO messages(sender, recipient, body, sent_at) VALUES (?, ?, ?, ?)",
            ("codex", "claude", "outgoing", "2025-01-04T00:00:00+00:00"),
        )
        self.db.execute(
            "INSERT INTO messages(sender, recipient, body, sent_at) VALUES (?, ?, ?, ?)",
            ("claude", "codex", "unread incoming", "2025-01-05T00:00:00+00:00"),
        )
        self.db.execute(
            "INSERT INTO messages(sender, recipient, body, sent_at) VALUES (?, ?, ?, ?)",
            ("unregistered", "also-unregistered", "not directory data", "2025-01-06T00:00:00+00:00"),
        )
        before = self.db.execute("SELECT id, received_at FROM messages ORDER BY id").fetchall()

        result = self.cli("list", "--key", aardvark_key)
        self.assertEqual(result.returncode, 0, result.stderr)
        listing = json.loads(result.stdout)
        self.assertEqual([item["name"] for item in listing], ["aardvark", "claude", "codex"])
        self.assertEqual(set(listing[0]), {"name", "created_at", "last_received_at", "last_sent_at"})
        by_name = {item["name"]: item for item in listing}
        self.assertEqual(by_name["aardvark"]["last_received_at"], "2025-01-01T00:00:00+00:00")
        self.assertIsNone(by_name["aardvark"]["last_sent_at"])
        self.assertEqual(by_name["claude"]["last_received_at"], "2025-01-04T00:00:00+00:00")
        self.assertEqual(by_name["claude"]["last_sent_at"], "2025-01-05T00:00:00+00:00")
        self.assertEqual(by_name["codex"]["last_received_at"], "2025-01-05T00:00:00+00:00")
        self.assertEqual(by_name["codex"]["last_sent_at"], "2025-01-04T00:00:00+00:00")
        self.assertNotIn("key", result.stdout)
        self.assertNotIn(aardvark_key, result.stdout)
        self.assertNotIn("key_hash", result.stdout)
        self.assertEqual(before, self.db.execute("SELECT id, received_at FROM messages ORDER BY id").fetchall())

        via_env = self.cli("list", env={"AGENT_MAILBOX_KEY": self.claude_key})
        self.assertEqual(via_env.returncode, 0, via_env.stderr)
        self.assertEqual(json.loads(via_env.stdout), listing)
        invalid = self.cli("list", "--key", "invalid-secret")
        self.assertNotEqual(invalid.returncode, 0)
        self.assertIn("invalid authentication key", invalid.stderr)
        self.assertNotIn("invalid-secret", invalid.stderr)
        mismatch = self.cli("list", "--as", "codex", "--key", self.claude_key)
        self.assertNotEqual(mismatch.returncode, 0)
        self.assertIn("identity assertion", mismatch.stderr)

    def test_list_accounts_without_messages_succeeds_with_null_timestamps(self):
        result = self.cli("list", "--key", self.claude_key)
        self.assertEqual(result.returncode, 0, result.stderr)
        listing = json.loads(result.stdout)
        self.assertEqual([item["name"] for item in listing], ["claude", "codex"])
        self.assertTrue(all(item["last_received_at"] is None and item["last_sent_at"] is None for item in listing))

    def test_send_authenticates_before_reading_stdin(self):
        env = self.clean_env()
        for key_args in ((), ("--key=invalid",), ("--key=" + self.claude_key, "--from", "codex")):
            with self.subTest(key_args=key_args):
                process = subprocess.Popen(
                    [sys.executable, str(SCRIPT), "--db", str(self.path), "send", "--to", "codex", *key_args],
                    stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                    text=True, env=env,
                )
                try:
                    self.assertEqual(process.wait(timeout=2), 2)
                finally:
                    if process.poll() is None:
                        process.kill()
                    process.communicate()

    def test_cli_stdin_peek_history_and_timeout(self):
        body = "Review ready.\nFeedback: example.md — round 1\n"
        sent = self.cli("send", "--key", self.claude_key, "--from", "claude", "--to", "codex", stdin=body)
        self.assertEqual(sent.returncode, 0, sent.stderr)
        message_id = json.loads(sent.stdout)["id"]
        for _ in range(2):
            peek = self.cli("inbox", "--key", self.codex_key)
            self.assertEqual(json.loads(peek.stdout)[0]["id"], message_id)
        received = self.cli("wait", "--key", self.codex_key, "--timeout", "0.1")
        self.assertEqual(received.returncode, 0, received.stderr)
        self.assertEqual(json.loads(received.stdout)[0]["body"], body)
        for command in (("receive",), ("wait", "--timeout", "0.02")):
            empty = self.cli(*command, "--key", self.codex_key)
            self.assertEqual(empty.returncode, 2)
            self.assertEqual(json.loads(empty.stdout), [])
        for key in (self.claude_key, self.codex_key):
            history = self.cli("history", "--key", key)
            self.assertEqual(json.loads(history.stdout)[0]["id"], message_id)
            self.assertIsNotNone(json.loads(history.stdout)[0]["received_at"])

    def test_cli_mismatched_assertions_all_commands(self):
        cases = (
            ("send", "--from", "codex", "--to", "elsewhere", "secret body"),
            ("receive", "--as", "codex"),
            ("wait", "--as", "codex", "--timeout", "0.01"),
            ("inbox", "--as", "codex"),
            ("history", "--as", "codex"),
            ("watch-json", "--as", "codex", "--timeout", "0.01"),
        )
        for command in cases:
            with self.subTest(command=command):
                result = self.cli(*command, "--key", self.claude_key)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("identity assertion", result.stderr)
                self.assertNotIn(self.claude_key, result.stderr)
        result = self.cli("history", "--as", "codex", "--key", self.claude_key)
        self.assertNotEqual(result.returncode, 0)

    def test_default_identity_and_explicit_matching_identity(self):
        self.assertEqual(self.cli("send", "--to", "unregistered", "queued", "--key", self.claude_key).returncode, 0)
        for option in (("receive", "--as", "codex"), ("inbox", "--as", "codex"), ("history", "--as", "codex")):
            result = self.cli(*option, "--key", self.codex_key)
            self.assertIn(result.returncode, (0, 2))
        history = json.loads(self.cli("history", "--key", self.claude_key).stdout)
        self.assertEqual(history[0]["sender"], "claude")
        self.assertEqual(history[0]["recipient"], "unregistered")

    def test_concurrent_cli_communication_and_wait(self):
        outcomes = {}
        def receiver():
            outcomes["receive"] = self.cli("wait", "--timeout", "3", "--poll", "0.01", "--key", self.codex_key)
        thread = threading.Thread(target=receiver)
        thread.start()
        time.sleep(0.05)
        outcomes["send"] = self.cli("send", "--to", "codex", "concurrent hello", "--key", self.claude_key)
        thread.join(timeout=5)
        self.assertFalse(thread.is_alive())
        self.assertEqual(outcomes["send"].returncode, 0, outcomes["send"].stderr)
        self.assertEqual(outcomes["receive"].returncode, 0, outcomes["receive"].stderr)
        self.assertEqual(json.loads(outcomes["receive"].stdout)[0]["body"], "concurrent hello")

    def test_cli_rejects_invalid_input(self):
        for args in (
            ("send", "--to", "codex", " ", "--key", self.claude_key),
            ("send", "--to", "bad name", "hello", "--key", self.claude_key),
            ("send", "--to", "../escape", "hello", "--key", self.claude_key),
            ("wait", "--timeout", "0", "--key", self.codex_key),
            ("wait", "--timeout", "nan", "--key", self.codex_key),
            ("wait", "--poll", "-1", "--key", self.codex_key),
            ("receive", "--limit", "0", "--key", self.codex_key),
        ):
            with self.subTest(args=args):
                result = self.cli(*args)
                self.assertEqual(result.returncode, 2)
                self.assertIn("error:", result.stderr)


if __name__ == "__main__":
    unittest.main()
