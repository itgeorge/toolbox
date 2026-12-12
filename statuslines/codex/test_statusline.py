#!/usr/bin/env python3
"""Tests for the Codex MCP statusline provider."""

from datetime import datetime, timedelta
import json
import os
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import statusline


def flatten_text(node):
    """Flatten a Codex UI tree into plain lines for readable assertions."""
    if node is None:
        return ""
    if isinstance(node, str):
        return node
    t = node.get("type")
    children = node.get("children", [])
    if t == "col":
        return "\n".join(flatten_text(c) for c in children)
    if t == "row":
        sep = " " * int(node.get("props", {}).get("gap", 0))
        return sep.join(flatten_text(c) for c in children)
    return "".join(flatten_text(c) for c in children)


def count_nodes(node):
    if node is None or isinstance(node, str):
        return 0
    return 1 + sum(count_nodes(c) for c in node.get("children", []))


def tree_depth(node, depth=0):
    if node is None or isinstance(node, str):
        return depth
    children = node.get("children", [])
    if not children:
        return depth
    return max(tree_depth(c, depth + 1) for c in children)


class TestCodexStatusline(unittest.TestCase):
    def test_full_snapshot_matches_agy_style(self):
        now = datetime.now().astimezone().replace(hour=10, minute=0, second=0, microsecond=0)
        same_day = now + timedelta(hours=3, minutes=7)
        later_week = now + timedelta(days=2, hours=4, minutes=23)

        state = {
            "account": {
                "rate_limits": [
                    {
                        "limit_id": "codex",
                        "limit_name": None,
                        "primary_limit": {
                            "used_percent": 35,
                            "window_minutes": 300,
                            "resets_at": int(same_day.timestamp()),
                        },
                        "secondary_limit": {
                            "used_percent": 66,
                            "window_minutes": 10080,
                            "resets_at": int(later_week.timestamp()),
                        },
                    }
                ]
            },
            "thread": {
                "model": {
                    "display_name": "gpt-6.1-sol",
                    "id": "gpt-6.1-sol",
                    "provider": "openai",
                    "reasoning_level": "high",
                },
                "workspace": {"cwd": os.path.expanduser("~/toolbox")},
                "usage": {
                    "context": {
                        "used_percentage": 42,
                        "context_window_size": 1_048_576,
                    }
                },
            },
        }

        tree = statusline.render(state, now_local=now)
        lines = flatten_text(tree).splitlines()
        self.assertEqual(lines[0], "gpt-6.1-sol (high) · ~/toolbox")
        self.assertEqual(
            lines[1],
            f"Session: 65% left (resets {same_day.strftime('%H:%M')}) | "
            f"Weekly: 34% left (resets {later_week.strftime('%a %H:%M')}) | "
            f"Context: 42%/1M",
        )
        # Verify Codex UI tree limits
        self.assertLessEqual(count_nodes(tree), 256)
        self.assertLessEqual(tree_depth(tree), 16)
        self.assertLessEqual(len(json.dumps(tree).encode("utf-8")), 64 * 1024)

    def test_color_thresholds_match_agy(self):
        self.assertEqual(statusline.remaining_color(10), "red")
        self.assertEqual(statusline.remaining_color(15), "red")
        self.assertEqual(statusline.remaining_color(16), "yellow")
        self.assertEqual(statusline.remaining_color(35), "yellow")
        self.assertEqual(statusline.remaining_color(36), "green")

        self.assertEqual(statusline.used_color(85), "red")
        self.assertEqual(statusline.used_color(65), "yellow")
        self.assertEqual(statusline.used_color(64), "green")

    def test_waiting_for_quota_and_computed_context(self):
        state = {
            "account": {"rate_limits": []},
            "thread": {
                "model": {"display_name": "gpt-6.1-sol"},
                "usage": {
                    "context": {
                        "used_tokens": 129_000,
                        "context_window_size": 258_000,
                    }
                },
            },
        }
        tree = statusline.render(state)
        lines = flatten_text(tree).splitlines()
        self.assertEqual(lines[0], "gpt-6.1-sol")
        self.assertEqual(lines[1], "Usage: waiting for quota… | Context: 50%/258k")

    def test_new_thread_falls_back_to_models_cache(self):
        with tempfile.TemporaryDirectory() as tmp:
            with open(os.path.join(tmp, "models_cache.json"), "w", encoding="utf-8") as f:
                json.dump(
                    {
                        "models": [
                            {
                                "slug": "gpt-6.1-sol",
                                "display_name": "GPT-6.1-Sol",
                                "context_window": 500000,
                            }
                        ]
                    },
                    f,
                )
            prev = os.environ.get("CODEX_HOME")
            os.environ["CODEX_HOME"] = tmp
            try:
                state = {
                    "account": {"rate_limits": []},
                    "thread": {
                        "model": {"display_name": "GPT-6.1-Sol", "reasoning_level": "high"},
                        "workspace": {"cwd": "/tmp"},
                        "usage": {"context": {}},
                    },
                }
                tree = statusline.render(state)
                lines = flatten_text(tree).splitlines()
                self.assertEqual(lines[0], "GPT-6.1-Sol (high) · /tmp")
                self.assertEqual(lines[1], "Usage: waiting for quota… | Context: 0%/500k")
            finally:
                if prev is None:
                    os.environ.pop("CODEX_HOME", None)
                else:
                    os.environ["CODEX_HOME"] = prev

    def test_empty_and_malformed_state_does_not_crash(self):
        for bad in ({}, None, {"account": None, "thread": None}):
            tree = statusline.render(bad)
            lines = flatten_text(tree).splitlines()
            self.assertEqual(lines[0], "Codex")
            self.assertEqual(lines[1], "Usage: waiting for quota…")

    def test_mcp_stdio_protocol_roundtrip(self):
        script = os.path.join(os.path.dirname(os.path.abspath(__file__)), "statusline.py")
        requests = [
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
            {"jsonrpc": "2.0", "id": 3, "method": "resources/list", "params": {}},
            {
                "jsonrpc": "2.0",
                "id": 4,
                "method": "resources/read",
                "params": {
                    "uri": statusline.URI,
                    "_meta": {
                        "com.openai/codex-statusline-state": {
                            "account": {
                                "rate_limits": [
                                    {
                                        "limit_id": "codex",
                                        "limit_name": None,
                                        "primary_limit": {
                                            "used_percent": 90,
                                            "window_minutes": 300,
                                            "resets_at": None,
                                        },
                                        "secondary_limit": None,
                                    }
                                ]
                            },
                            "thread": {
                                "model": {"display_name": "gpt-6.1-sol"},
                                "workspace": {"cwd": "/tmp"},
                                "usage": {"context": {"used_percentage": 88, "context_window_size": 258000}},
                            },
                        }
                    },
                },
            },
        ]
        clean_env = {
            k: v for k, v in os.environ.items()
            if k.upper() not in ("PYTHONUTF8", "PYTHONIOENCODING")
        }
        proc = subprocess.run(
            [sys.executable, "-u", script],
            input=("\n".join(json.dumps(r) for r in requests) + "\n").encode("utf-8"),
            capture_output=True,
            check=True,
            timeout=10,
            env=clean_env,
        )
        self.assertNotIn(b"\r\n", proc.stdout)
        stdout_text = proc.stdout.decode("utf-8")
        replies = [json.loads(line) for line in stdout_text.strip().splitlines()]
        # Notification produces no reply, so 4 replies total.
        self.assertEqual([r["id"] for r in replies], [1, 2, 3, 4])

        tools = replies[1]["result"]["tools"]
        self.assertEqual(len(tools), 1)
        entrypoints = tools[0]["_meta"]["openai/ui"]["entrypoints"]
        self.assertEqual(
            entrypoints,
            [{"type": "statusline", "resourceUri": statusline.URI}],
        )

        contents = replies[3]["result"]["contents"]
        self.assertEqual(len(contents), 1)
        self.assertEqual(contents[0]["uri"], statusline.URI)
        self.assertEqual(contents[0]["mimeType"], "application/json")
        tree = json.loads(contents[0]["text"])
        lines = flatten_text(tree).splitlines()
        self.assertEqual(lines[0], "gpt-6.1-sol · /tmp")
        self.assertEqual(lines[1], "Session: 10% left | Context: 88%/258k")


if __name__ == "__main__":
    unittest.main()
