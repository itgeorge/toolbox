import importlib.util
from io import BytesIO
import json
from pathlib import Path
import unittest
from unittest.mock import patch


SCRIPT = Path(__file__).resolve().parents[2] / "skills" / "agent-mailbox" / "scripts" / "codex_wake.py"
SPEC = importlib.util.spec_from_file_location("codex_wake", SCRIPT)
if SPEC is None or SPEC.loader is None:
    raise ImportError(f"cannot load codex_wake helper at {SCRIPT}")
codex_wake = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(codex_wake)


class DelayUntilTests(unittest.TestCase):
    def test_returns_latest_reset_plus_thirty_when_a_window_is_at_limit(self):
        windows = [
            {"used_percent": 99, "resets_at": 120},
            {"used_percent": 100, "resets_at": 240},
        ]
        self.assertEqual(codex_wake.delay_until(windows), 270)

    def test_returns_zero_below_limit(self):
        windows = [
            {"used_percent": 98, "resets_at": 120},
            {"used_percent": 50, "resets_at": 240},
        ]
        self.assertEqual(codex_wake.delay_until(windows), 0)


class QuotaTests(unittest.TestCase):
    def test_reads_newest_valid_codex_token_count_and_ignores_noise(self):
        old = {"used_percent": 99, "resets_at": 1_800_000_010}
        primary = {"used_percent": 99, "resets_at": 1_800_000_100}
        secondary = {"used_percent": 25, "resets_at": 1_800_000_200}
        records = [
            {"type": "event_msg", "payload": {"type": "token_count", "rate_limits": {
                "limit_id": "codex", "primary": old,
            }}},
            {"type": "event_msg", "payload": {"type": "other", "rate_limits": {
                "limit_id": "codex", "primary": {"used_percent": 1, "resets_at": 1_800_000_001},
            }}},
            {"type": "event_msg", "payload": {"type": "token_count", "rate_limits": {
                "limit_id": "other", "primary": old,
            }}},
            {"type": "event_msg", "payload": {"type": "token_count", "rate_limits": {
                "limit_id": "codex", "primary": primary, "secondary": secondary,
            }}},
        ]
        text = "\n".join(json.dumps(item) for item in records) + '\n{"type":"event_msg"'
        with patch.object(Path, "open", return_value=BytesIO(text.encode("utf-8"))):
            self.assertEqual(codex_wake.quota(Path("synthetic-codex-log.jsonl")),
                             [primary, secondary])

    def test_ignores_partial_and_primary_missing_events(self):
        events = [
            {"type": "event_msg", "payload": {"type": "token_count", "rate_limits": {
                "limit_id": "codex", "secondary": {"used_percent": 98, "resets_at": 1_800_000_010},
            }}},
            {"type": "event_msg", "payload": {"type": "token_count", "rate_limits": {
                "limit_id": "codex", "primary": {"used_percent": 42, "resets_at": 1_800_000_090},
            }}},
        ]
        text = "\n".join(json.dumps(item) for item in events) + "\n{partial"
        with patch.object(Path, "open", return_value=BytesIO(text.encode("utf-8"))):
            self.assertEqual(codex_wake.quota(Path("synthetic-codex-log.jsonl")),
                             [{"used_percent": 42, "resets_at": 1_800_000_090}])

    def test_returns_empty_when_no_valid_primary_exists(self):
        text = json.dumps({"type": "event_msg", "payload": {"type": "token_count",
                           "rate_limits": {"limit_id": "codex"}}})
        with patch.object(Path, "open", return_value=BytesIO(text.encode("utf-8"))):
            self.assertEqual(codex_wake.quota(Path("synthetic-codex-log.jsonl")), [])


class StepTests(unittest.TestCase):
    def setUp(self):
        self.state = {"notified": []}
        self.calls = []

        def notify():
            self.calls.append("wake")
            return "queued"

        self.notify = notify

    def test_keeps_legacy_notification_state_as_an_active_episode(self):
        state = {"notified": [1]}
        now = 1_800_000_000
        codex_wake.step(state, {1, 2, 3}, [], now, self.notify)
        self.assertEqual(self.calls, [])
        self.assertEqual(state["notified"], [1, 2, 3])

    def test_aggregates_new_messages_until_inbox_is_observed_empty(self):
        state = {"notified": []}
        now = 1_800_000_000
        codex_wake.step(state, {1}, [], now, self.notify)
        codex_wake.step(state, {2, 3}, [], now + 1, self.notify)
        codex_wake.step(state, {3}, [], now + 2, self.notify)
        self.assertEqual(self.calls, ["wake"])
        self.assertEqual(state["notified"], [3])
        codex_wake.step(state, set(), [], now + 3, self.notify)
        codex_wake.step(state, {4}, [], now + 4, self.notify)
        self.assertEqual(self.calls, ["wake", "wake"])

    def test_clears_notified_when_inbox_is_empty(self):
        state = {"notified": [4, 5]}
        codex_wake.step(state, set(), [], 100, self.notify)
        self.assertEqual(state["notified"], [])
        self.assertEqual(self.calls, [])

    def test_defers_and_wakes_once_after_reset_if_messages_remain(self):
        state = {"notified": []}
        base = 1_800_000_000
        limited = [{"used_percent": 100, "resets_at": base + 20}]
        codex_wake.step(state, {7}, limited, base, self.notify)
        self.assertEqual(self.calls, [])
        self.assertEqual(state["notified"], [])
        self.assertFalse(state["wake_queued"])
        codex_wake.step(state, {7}, limited, base + 49, self.notify)
        self.assertEqual(self.calls, [])
        self.assertEqual(state["notified"], [])
        codex_wake.step(state, {7}, limited, base + 50, self.notify)
        self.assertEqual(self.calls, ["wake"])
        self.assertEqual(state["notified"], [7])
        self.assertTrue(state["wake_queued"])
        codex_wake.step(state, {7}, limited, base + 51, self.notify)
        self.assertEqual(self.calls, ["wake"])

    def test_stale_queued_notice_instructs_inbox_check_before_action(self):
        self.assertIn("If the inbox is empty", codex_wake.NOTICE)
        self.assertIn("drain it in one pass", codex_wake.NOTICE)


if __name__ == "__main__":
    unittest.main()
