#!/usr/bin/env python3
"""Durably journal mailbox deliveries and optionally relay selected messages."""

import argparse
import json
import math
import os
from pathlib import Path
import sys
import time

import mailbox

DEFAULT_TIMEOUT = 21600


def positive_float(value):
    number = float(value)
    if not math.isfinite(number) or number <= 0:
        raise argparse.ArgumentTypeError("must be finite and positive")
    return number


def positive_int(value):
    number = int(value)
    if number <= 0:
        raise argparse.ArgumentTypeError("must be positive")
    return number


def append_record(stream, message):
    line = json.dumps(message, ensure_ascii=False, separators=(",", ":"))
    stream.write(line + "\n")
    stream.flush()
    os.fsync(stream.fileno())
    print(json.dumps(message, ensure_ascii=False), flush=True)


def resolve_paths(args, parser):
    mb_dir = args.mailbox_dir
    if mb_dir is None:
        env_dir = os.environ.get("AGENT_MAILBOX_DIR")
        if env_dir:
            mb_dir = Path(env_dir).expanduser()
    else:
        mb_dir = mb_dir.expanduser()

    db_path = args.db.expanduser() if args.db is not None else None
    if db_path is None:
        if mb_dir is not None:
            db_path = mb_dir / "mailbox.sqlite3"
        else:
            env_db = os.environ.get("AGENT_MAILBOX_DB")
            if env_db:
                db_path = Path(env_db).expanduser()
    if db_path is None:
        parser.error("specify --dir <mailbox-dir> (or AGENT_MAILBOX_DIR) or --db <sqlite-path>")

    key_file = args.key_file.expanduser() if args.key_file is not None else None
    if key_file is None and mb_dir is not None and args.as_identity:
        key_file = mb_dir / "keys" / f"{args.as_identity}.key"
    if key_file is None:
        parser.error("specify --key-file <path> (or --dir <mailbox-dir> with --as <name>)")

    out_path = args.out.expanduser() if args.out is not None else None
    if out_path is None:
        if mb_dir is not None:
            name = args.as_identity or "listener"
            out_path = mb_dir / f"{name}-listener.jsonl"
        else:
            out_path = db_path.parent / "listener.jsonl"

    return db_path, key_file, out_path


def run(args, db_path, key_file, out_path):
    key = mailbox.load_key_file(key_file)
    db = mailbox.connect(db_path)
    try:
        identity = mailbox.authenticate(db, key)
        if args.as_identity and args.as_identity != identity:
            raise ValueError("identity assertion does not match authentication key")
        deadline = time.monotonic() + args.timeout
        out_path.parent.mkdir(parents=True, exist_ok=True)
        # Create private output when new; preserve permissions of an existing journal.
        fd = os.open(out_path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        with os.fdopen(fd, "a", encoding="utf-8") as journal:
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                messages = mailbox.wait(
                    db, identity, timeout=remaining, poll=args.poll, limit=args.limit
                )
                if not messages:
                    break
                for message in messages:
                    # Receipt is committed by mailbox.wait before this durable journal write.
                    append_record(journal, message)
                    if (args.forward_to and args.forward_prefix is not None
                            and message["body"].startswith(args.forward_prefix)):
                        envelope = json.dumps({
                            "type": "agent-mailbox-forward",
                            "message": message,
                        }, ensure_ascii=False, separators=(",", ":"))
                        try:
                            forwarded = mailbox.send(db, identity, args.forward_to, envelope)
                        except Exception as exc:
                            raise RuntimeError(
                                f"forward failed for journaled message id={message['id']}; "
                                f"recover from {out_path}: {exc}"
                            ) from exc
                        print(json.dumps({"forwarded": forwarded["id"],
                                          "source_message": message["id"]}), flush=True)
        return 0
    finally:
        db.close()


def main(argv=None):
    if hasattr(sys.stdin, "reconfigure"):
        sys.stdin.reconfigure(encoding="utf-8")
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dir", dest="mailbox_dir", type=Path,
                        help="project-local mailbox directory (or AGENT_MAILBOX_DIR)")
    parser.add_argument("--db", type=Path,
                        help="shared SQLite mailbox database (overrides <dir>/mailbox.sqlite3)")
    parser.add_argument("--key-file", type=Path,
                        help="private file containing this identity's key (mode 0600 or stricter)")
    parser.add_argument("--as", dest="as_identity", help="identity assertion (also selects <dir>/keys/<name>.key with --dir)")
    parser.add_argument("--out", type=Path,
                        help="append-only JSONL delivery journal (default: <dir>/<name>-listener.jsonl or <db-dir>/listener.jsonl)")
    parser.add_argument("--timeout", type=positive_float, default=DEFAULT_TIMEOUT,
                        help="total run budget in seconds (default: 21600)")
    parser.add_argument("--poll", type=positive_float, default=0.5,
                        help="seconds between inbox checks")
    parser.add_argument("--limit", type=positive_int, default=10,
                        help="maximum messages per receive batch")
    parser.add_argument("--forward-to", help="recipient for selected-message relay")
    parser.add_argument("--forward-prefix",
                        help="forward only bodies starting with this exact prefix; requires --forward-to")
    args = parser.parse_args(argv)
    if args.forward_prefix is not None and not args.forward_to:
        parser.error("--forward-prefix requires --forward-to")
    db_path, key_file, out_path = resolve_paths(args, parser)
    try:
        return run(args, db_path, key_file, out_path)
    except (OSError, ValueError, RuntimeError) as exc:
        print(f"listen: {exc}", file=sys.stderr, flush=True)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
