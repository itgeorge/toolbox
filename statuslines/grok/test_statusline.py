#!/usr/bin/env python3
"""Tests for the Grok CLI statusline script."""

from datetime import datetime, timedelta, timezone
import json
import os
import re
import stat
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import statusline


ANSI_RE = re.compile(r"\033\[[0-9;]*m")


def strip_ansi(text):
    return ANSI_RE.sub("", text)


class TestGrokStatusline(unittest.TestCase):
    def test_monthly_usage_and_context_formatting(self):
        now = datetime(2026, 12, 12, 12, 0, tzinfo=timezone.utc).astimezone()
        usage = {
            "status": "ok",
            "plan": "Pro",
            "period": "monthly",
            "usedPercent": 16.27,
            "resetsAt": "2027-01-02T13:37:09Z",
        }
        payload = {
            "context_window": {
                "used_percentage": 25,
                "context_window_size": 256_000,
            }
        }
        out = statusline.render(payload, usage, now_local=now)
        self.assertIn("\033[32m84%\033[0m", out)
        self.assertIn("\033[32m25%\033[0m", out)
        self.assertEqual(
            strip_ansi(out),
            "Monthly: 84% left (resets Jan 02) | Context: 25%/256k",
        )

    def test_weekly_and_same_day_reset_formatting(self):
        now = datetime.now().astimezone().replace(hour=10, minute=0, second=0, microsecond=0)
        same_day = now + timedelta(hours=3, minutes=5)
        three_days = now + timedelta(days=3, hours=2, minutes=15)

        u_today = {"status": "ok", "period": "session", "usedPercent": 90, "resetsAt": same_day.isoformat()}
        out_today = statusline.render({}, u_today, now_local=now)
        self.assertIn("\033[31m10%\033[0m", out_today)
        self.assertEqual(strip_ansi(out_today), f"Session: 10% left (resets {same_day.strftime('%H:%M')})")

        u_week = {"status": "ok", "period": "weekly", "usedPercent": 70, "resetsAt": three_days.isoformat()}
        out_week = statusline.render({}, u_week, now_local=now)
        self.assertIn("\033[33m30%\033[0m", out_week)
        self.assertEqual(strip_ansi(out_week), f"Weekly: 30% left (resets {three_days.strftime('%a %H:%M')})")

    def test_computed_context_uses_live_context_tokens_only(self):
        payload = {
            "context_window": {
                "context_window_size": 1_048_576,
                "context_tokens": 900_000,
                "session_input_tokens": 5_000_000,
            }
        }
        out = statusline.render(payload, None)
        self.assertIn("\033[31m86%\033[0m", out)
        self.assertEqual(strip_ansi(out), "Usage: waiting for quota… | Context: 86%/1M")

    def test_cli_caching_avoids_refetch_on_state_and_refreshes_on_timer(self):
        script = os.path.join(os.path.dirname(os.path.abspath(__file__)), "statusline.py")
        with tempfile.TemporaryDirectory() as tmp:
            counter_file = os.path.join(tmp, "calls.txt")
            cache_file = os.path.join(tmp, "cache.json")
            fake_grok = os.path.join(tmp, "grok")
            with open(fake_grok, "w", encoding="utf-8") as f:
                f.write(
                    "#!/bin/sh\n"
                    f"echo call >> '{counter_file}'\n"
                    "printf '%s\\n' '{\"status\":\"ok\",\"period\":\"monthly\",\"usedPercent\":20,\"resetsAt\":\"2027-01-02T13:37:09Z\"}'\n"
                )
            os.chmod(fake_grok, os.stat(fake_grok).st_mode | stat.S_IXUSR)

            env = dict(os.environ)
            env["GROK_BIN"] = fake_grok
            env["GROK_STATUSLINE_CACHE"] = cache_file

            def run_once(trigger):
                payload = json.dumps(
                    {
                        "trigger": trigger,
                        "context_window": {"used_percentage": 12, "context_window_size": 256_000},
                    }
                )
                return subprocess.run(
                    [sys.executable, script],
                    input=payload + "\n",
                    text=True,
                    capture_output=True,
                    env=env,
                    check=True,
                    timeout=5,
                )

            # First state run populates cache (1 call)
            r1 = run_once("state")
            self.assertIn("Monthly: 80% left", strip_ansi(r1.stdout))
            # Second state run reads cache (still 1 call)
            r2 = run_once("state")
            self.assertIn("Monthly: 80% left", strip_ansi(r2.stdout))
            with open(counter_file, "r", encoding="utf-8") as f:
                self.assertEqual(len(f.read().splitlines()), 1)

            # refresh_interval forces a refresh (2 calls)
            r3 = run_once("refresh_interval")
            self.assertIn("Monthly: 80% left", strip_ansi(r3.stdout))
            with open(counter_file, "r", encoding="utf-8") as f:
                self.assertEqual(len(f.read().splitlines()), 2)


if __name__ == "__main__":
    unittest.main()
