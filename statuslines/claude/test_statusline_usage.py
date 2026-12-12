#!/usr/bin/env python3
"""Tests for Claude Code cross-platform Python statusline."""

from datetime import datetime
import json
import os
from pathlib import Path
import tempfile
import unittest

import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import importlib.util

SPEC = importlib.util.spec_from_file_location(
    "statusline_usage", Path(__file__).resolve().parent / "statusline-usage.py"
)
statusline_usage = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(statusline_usage)


class TestClaudeStatusline(unittest.TestCase):
    def test_renders_usage_context_and_caches_rate_limits(self):
        reset_dt = datetime(2026, 12, 12, 17, 30).astimezone()
        payload = {
            "rate_limits": {
                "five_hour": {
                    "used_percentage": 23.45,
                    "resets_at": reset_dt.timestamp(),
                },
                "seven_day": {
                    "used_percentage": 41,
                },
            },
            "context_window": {
                "used_percentage": 18.4,
                "context_window_size": 1_000_000,
            },
        }
        with tempfile.TemporaryDirectory() as tmp:
            cache_path = Path(tmp) / "usage-rate-limits.json"
            out = statusline_usage.render(payload, cache_path=cache_path)
            self.assertEqual(
                out,
                f"5h 23.4% (resets at {reset_dt.strftime('%H:%M')}) · 7d 41% · 18% / 1M",
            )
            cached = json.loads(cache_path.read_text(encoding="utf-8"))
            self.assertEqual(cached["rate_limits"], payload["rate_limits"])
            self.assertIsInstance(cached["saved_at"], int)

            # Unchanged rate_limits does not rewrite saved_at.
            first_saved = cached["saved_at"]
            statusline_usage.render(payload, cache_path=cache_path)
            cached2 = json.loads(cache_path.read_text(encoding="utf-8"))
            self.assertEqual(cached2["saved_at"], first_saved)

    def test_missing_rate_limits_still_shows_context(self):
        payload = {
            "context_window": {
                "used_percentage": 50,
                "context_window_size": 200_000,
            }
        }
        self.assertEqual(statusline_usage.render(payload), "usage: n/a · 50% / 200k")

    def test_empty_input(self):
        self.assertEqual(statusline_usage.render({}), "usage: n/a")


if __name__ == "__main__":
    unittest.main()
