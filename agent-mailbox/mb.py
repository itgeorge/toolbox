#!/usr/bin/env python3
"""Cross-platform entrypoint for the `mb` project-local mailbox shortcut."""

import os
import sys

import listen
import mailbox


def usage():
    print("Usage: mb [--dir <mailbox-dir>] register <name>", file=sys.stderr)
    print(
        "       mb [--dir <mailbox-dir>] <name> <send|wait|receive|inbox|history|list|watch-json|listen> [args...]",
        file=sys.stderr,
    )
    return 2


def main(argv=None):
    args = list(sys.argv[1:] if argv is None else argv)
    mb_dir = os.environ.get("AGENT_MAILBOX_DIR", "")

    if args and args[0] == "--dir":
        if len(args) < 2:
            print("mb: --dir requires a path", file=sys.stderr)
            return 2
        mb_dir = args[1]
        args = args[2:]

    if not mb_dir or len(args) < 2:
        return usage()

    if args[0] == "register":
        who = args[1]
        rest = args[2:]
        return mailbox.main(["--dir", mb_dir, "register", "--name", who, *rest])

    who, cmd = args[0], args[1]
    rest = args[2:]

    if cmd == "send":
        return mailbox.main(["--dir", mb_dir, "send", "--from", who, *rest])
    if cmd == "listen":
        return listen.main(["--dir", mb_dir, "--as", who, *rest])
    if cmd in ("wait", "receive", "inbox", "history", "list", "watch-json"):
        return mailbox.main(["--dir", mb_dir, cmd, "--as", who, *rest])

    print(f"mb: unknown command '{cmd}'", file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
