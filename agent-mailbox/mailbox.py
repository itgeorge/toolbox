#!/usr/bin/env python3
"""Persistent, local agent mailboxes. Python standard library only."""

import argparse
from datetime import datetime, timezone
import hashlib
import hmac
import json
import math
import os
from pathlib import Path
import secrets
import sqlite3
import stat
import sys
import time


def timestamp():
    return datetime.now(timezone.utc).isoformat()


def connect(path):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path, timeout=10, isolation_level=None)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA busy_timeout = 10000")
    db.execute("""
        CREATE TABLE IF NOT EXISTS messages (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            sender TEXT NOT NULL,
            recipient TEXT NOT NULL,
            body TEXT NOT NULL,
            sent_at TEXT NOT NULL,
            received_at TEXT
        )
    """)
    db.execute("""
        CREATE INDEX IF NOT EXISTS inbox ON messages(recipient, received_at, id)
    """)
    # Safe for existing databases: registration metadata is additive and messages
    # (including unregistered senders/recipients) are left untouched.
    db.execute("""
        CREATE TABLE IF NOT EXISTS accounts (
            name TEXT PRIMARY KEY,
            key_hash TEXT NOT NULL UNIQUE,
            created_at TEXT NOT NULL
        )
    """)
    return db


def load_key_file(path):
    """Read a private key file (mode 0600 or stricter) without exposing its contents."""
    path = Path(path)
    if not path.is_file():
        raise ValueError(f"key file does not exist or is not a regular file: {path}")
    if os.name == "posix" and stat.S_IMODE(path.stat().st_mode) & 0o077:
        raise ValueError(f"key file permissions are too broad (use chmod 600): {path}")
    key = path.read_text(encoding="utf-8").strip()
    if not key:
        raise ValueError(f"key file is empty: {path}")
    return key


def write_key_file(path, key):
    """Atomically create a private key file (mode 0600); never overwrites an existing file."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    if os.name == "posix":
        try:
            # Restrict keys/ directory if we created or own it.
            if path.parent.name == "keys":
                os.chmod(path.parent, 0o700)
        except OSError:
            pass
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        raise ValueError(f"key file already exists: {path}")
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(key + "\n")


def register(db, account_name):
    key = secrets.token_urlsafe(32)
    key_hash = hashlib.sha256(key.encode("utf-8")).hexdigest()
    try:
        db.execute(
            "INSERT INTO accounts(name, key_hash, created_at) VALUES (?, ?, ?)",
            (account_name, key_hash, timestamp()),
        )
    except sqlite3.IntegrityError:
        if db.execute("SELECT 1 FROM accounts WHERE name = ?", (account_name,)).fetchone():
            raise ValueError(f"identity '{account_name}' is already registered")
        raise ValueError("could not register identity")
    return key


def authenticate(db, key):
    if not key:
        raise ValueError(
            "authentication key required; provide --key, --key-file, AGENT_MAILBOX_KEY, "
            "or --dir with --as/--from"
        )
    digest = hashlib.sha256(key.encode("utf-8")).hexdigest()
    # Compare hashes in constant time; keys are high-entropy random secrets.
    for row in db.execute("SELECT name, key_hash FROM accounts"):
        if hmac.compare_digest(row["key_hash"], digest):
            return row["name"]
    raise ValueError("invalid authentication key")


def send(db, sender, recipient, body):
    cursor = db.execute(
        "INSERT INTO messages(sender, recipient, body, sent_at) VALUES (?, ?, ?, ?)",
        (sender, recipient, body, timestamp()),
    )
    return dict(db.execute("SELECT * FROM messages WHERE id = ?", (cursor.lastrowid,)).fetchone())


def receive(db, recipient, limit=1):
    """Atomically mark and return unread messages; concurrent readers cannot duplicate delivery."""
    db.execute("BEGIN IMMEDIATE")
    try:
        rows = db.execute(
            "SELECT * FROM messages WHERE recipient = ? AND received_at IS NULL ORDER BY id LIMIT ?",
            (recipient, limit),
        ).fetchall()
        received_at = timestamp()
        messages = []
        for row in rows:
            db.execute("UPDATE messages SET received_at = ? WHERE id = ?", (received_at, row["id"]))
            message = dict(row)
            message["received_at"] = received_at
            messages.append(message)
        db.execute("COMMIT")
        return messages
    except BaseException:
        db.execute("ROLLBACK")
        raise


def wait(db, recipient, timeout=60, poll=0.5, limit=1):
    deadline = time.monotonic() + timeout
    while True:
        messages = receive(db, recipient, limit)
        if messages:
            return messages
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return []
        time.sleep(min(poll, remaining))


def positive_int(value):
    number = int(value)
    if number <= 0:
        raise argparse.ArgumentTypeError("must be positive")
    return number


def positive_float(value):
    number = float(value)
    if not math.isfinite(number) or number <= 0:
        raise argparse.ArgumentTypeError("must be finite and positive")
    return number


def name(value):
    if not value or any(c.isspace() for c in value) or "/" in value or "\\" in value or value in (".", ".."):
        raise argparse.ArgumentTypeError(
            "inbox names must be nonempty, contain no whitespace or path separators"
        )
    return value


def resolve_paths(args, parser):
    """Resolve mailbox directory and SQLite path from flags or environment."""
    mb_dir = args.mailbox_dir
    if mb_dir is None:
        env_dir = os.environ.get("AGENT_MAILBOX_DIR")
        if env_dir:
            mb_dir = Path(env_dir).expanduser()
    else:
        mb_dir = mb_dir.expanduser()

    db_path = args.db
    if db_path is None:
        if mb_dir is not None:
            db_path = mb_dir / "mailbox.sqlite3"
        else:
            env_db = os.environ.get("AGENT_MAILBOX_DB")
            if env_db:
                db_path = Path(env_db).expanduser()
    else:
        db_path = db_path.expanduser()

    if db_path is None:
        parser.error(
            "specify --dir <mailbox-dir> (or AGENT_MAILBOX_DIR) or --db <sqlite-path> (or AGENT_MAILBOX_DB)"
        )
    return mb_dir, db_path


def resolve_key(args, mb_dir, asserted):
    if args.key is not None:
        return args.key
    if args.key_file is not None:
        return load_key_file(args.key_file.expanduser())
    env_key = os.environ.get("AGENT_MAILBOX_KEY")
    if env_key:
        return env_key
    if mb_dir is not None and asserted is not None:
        return load_key_file(mb_dir / "keys" / f"{asserted}.key")
    return None


def add_auth_args(sub, identity_flag="--as", identity_dest="recipient"):
    sub.add_argument("--key", help="identity key (or AGENT_MAILBOX_KEY)")
    sub.add_argument("--key-file", type=Path, help="private key file (mode 0600 or stricter)")
    sub.add_argument(identity_flag, dest=identity_dest, type=name, help="identity assertion (also selects <dir>/keys/<name>.key with --dir)")


def main(argv=None):
    if hasattr(sys.stdin, "reconfigure"):
        sys.stdin.reconfigure(encoding="utf-8")
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--dir", dest="mailbox_dir", type=Path,
        help="project-local mailbox directory containing mailbox.sqlite3 and keys/<name>.key (or AGENT_MAILBOX_DIR)",
    )
    parser.add_argument(
        "--db", type=Path,
        help="shared SQLite file (overrides <dir>/mailbox.sqlite3; or AGENT_MAILBOX_DB)",
    )
    commands = parser.add_subparsers(dest="command", required=True)

    registration = commands.add_parser("register", help="register an identity and create its key")
    registration.add_argument("--name", dest="account_name", required=True, type=name)
    registration.add_argument(
        "--key-file", type=Path,
        help="write key (mode 0600) to this file instead of printing it (default with --dir: <dir>/keys/<name>.key)",
    )
    registration.add_argument(
        "--stdout-key", action="store_true",
        help="print the key to stdout instead of writing <dir>/keys/<name>.key when using --dir",
    )

    sending = commands.add_parser("send", help="queue a message")
    add_auth_args(sending, identity_flag="--from", identity_dest="sender")
    sending.add_argument("--to", dest="recipient", required=True, type=name)
    sending.add_argument("message", nargs="?", help="message body; omitted reads stdin")

    listing = commands.add_parser("list", help="list registered identities and message activity")
    add_auth_args(listing)

    for command in ("receive", "wait", "inbox", "history", "watch-json"):
        sub = commands.add_parser(command, help={
            "receive": "receive unread messages without waiting",
            "wait": "wait for unread messages, then receive them",
            "inbox": "peek at unread messages without receiving them",
            "history": "show sent and received messages, including already received mail",
            "watch-json": "one bounded wait returning pi-watch recurring JSON check output",
        }[command])
        add_auth_args(sub)
        default_limit = 10 if command == "watch-json" else (1 if command in ("receive", "wait") else 100)
        sub.add_argument("--limit", type=positive_int, default=default_limit)
        if command in ("wait", "watch-json"):
            default_timeout = 540 if command == "watch-json" else 60
            sub.add_argument("--timeout", type=positive_float, default=default_timeout,
                             help=f"seconds (default: {default_timeout})")
            sub.add_argument("--poll", type=positive_float, default=0.5, help="seconds between checks")

    args = parser.parse_args(argv)
    mb_dir, db_path = resolve_paths(args, parser)
    db = connect(db_path)
    try:
        if args.command == "register":
            target_key_file = args.key_file.expanduser() if args.key_file is not None else None
            if target_key_file is None and mb_dir is not None and not args.stdout_key:
                target_key_file = mb_dir / "keys" / f"{args.account_name}.key"
            if target_key_file is not None and target_key_file.exists():
                parser.error(f"key file already exists: {target_key_file}")
            try:
                key = register(db, args.account_name)
                if target_key_file is not None:
                    write_key_file(target_key_file, key)
            except ValueError as exc:
                parser.error(str(exc))
            if target_key_file is not None:
                print(
                    json.dumps(
                        {"name": args.account_name, "key_file": str(target_key_file)},
                        ensure_ascii=False,
                    ),
                    flush=True,
                )
            else:
                print(
                    json.dumps({"name": args.account_name, "key": key}, ensure_ascii=False),
                    flush=True,
                )
            return 0

        asserted = args.sender if args.command == "send" else args.recipient
        try:
            supplied_key = resolve_key(args, mb_dir, asserted)
            identity = authenticate(db, supplied_key)
            if asserted is not None and asserted != identity:
                raise ValueError("identity assertion does not match authentication key")
        except ValueError as exc:
            parser.error(str(exc))

        if args.command == "list":
            result = [dict(row) for row in db.execute("""
                SELECT accounts.name, accounts.created_at,
                       (SELECT MAX(messages.sent_at) FROM messages
                        WHERE messages.recipient = accounts.name) AS last_received_at,
                       (SELECT MAX(messages.sent_at) FROM messages
                        WHERE messages.sender = accounts.name) AS last_sent_at
                FROM accounts
                ORDER BY accounts.name
            """)]
        elif args.command == "send":
            body = args.message if args.message is not None else sys.stdin.read()
            if not body.strip():
                parser.error("message must not be empty")
            result = send(db, identity, args.recipient, body)
        elif args.command == "receive":
            result = receive(db, identity, args.limit)
        elif args.command == "wait":
            result = wait(db, identity, args.timeout, args.poll, args.limit)
        elif args.command == "watch-json":
            messages = wait(db, identity, args.timeout, args.poll, args.limit)
            if not messages:
                sample = {"triggered": False, "key": f"mailbox:{identity}"}
            else:
                ids = "-".join(str(m["id"]) for m in messages)
                sample = {
                    "triggered": True,
                    "key": f"mailbox:{identity}:{ids}",
                    "message": json.dumps(messages, ensure_ascii=False),
                }
            print(json.dumps(sample, ensure_ascii=False), flush=True)
            return 0
        elif args.command == "inbox":
            result = [dict(row) for row in db.execute(
                "SELECT * FROM messages WHERE recipient = ? AND received_at IS NULL ORDER BY id LIMIT ?",
                (identity, args.limit),
            )]
        else:
            result = [dict(row) for row in db.execute(
                "SELECT * FROM messages WHERE sender = ? OR recipient = ? ORDER BY id DESC LIMIT ?",
                (identity, identity, args.limit),
            )]
        print(json.dumps(result, ensure_ascii=False, indent=2), flush=True)
        return 2 if args.command in ("receive", "wait") and not result else 0
    finally:
        db.close()


if __name__ == "__main__":
    raise SystemExit(main())
