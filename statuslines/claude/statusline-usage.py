#!/usr/bin/env python3
"""Claude Code status line: show 5h/7d plan usage, reset time, and context window.

Cross-platform Python equivalent of statusline-usage.sh (no jq or bash needed).
Also caches rate_limits to $CLAUDE_CONFIG_DIR/usage-rate-limits.json (or
~/.claude/usage-rate-limits.json) when changed.
"""

from datetime import datetime
import json
import math
import os
from pathlib import Path
import sys
import time


def as_finite_number(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    val = float(value)
    return val if math.isfinite(val) else None


def fmt_context(cw):
    if not isinstance(cw, dict):
        return ""
    pct = as_finite_number(cw.get("used_percentage"))
    size = as_finite_number(cw.get("context_window_size"))
    if pct is None or size is None or size <= 0:
        return ""
    if size >= 1_000_000:
        w = f"{round(size / 1_000_000 * 10) / 10:g}M"
    else:
        w = f"{round(size / 1000)}k"
    return f" · {round(pct)}% / {w}"


def fmt_pct_field(bucket):
    if not isinstance(bucket, dict):
        return "?"
    val = bucket.get("used_percentage")
    if val is None or isinstance(val, bool):
        return "?"
    return str(val)[:4]


def cache_rate_limits(rate_limits, cache_path):
    try:
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        existing = None
        if cache_path.is_file():
            try:
                existing = json.loads(cache_path.read_text(encoding="utf-8")).get("rate_limits")
            except (OSError, ValueError, AttributeError):
                existing = None
        if existing != rate_limits:
            payload = {"saved_at": int(time.time()), "rate_limits": rate_limits}
            tmp_path = cache_path.with_name(cache_path.name + ".tmp")
            tmp_path.write_text(
                json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n",
                encoding="utf-8",
            )
            os.replace(tmp_path, cache_path)
    except OSError:
        pass


def render(data, cache_path=None):
    if not isinstance(data, dict):
        return "usage: n/a"

    ctx_seg = fmt_context(data.get("context_window"))
    rl = data.get("rate_limits")
    if not rl or not isinstance(rl, dict):
        return f"usage: n/a{ctx_seg}"

    if cache_path is not None:
        cache_rate_limits(rl, cache_path)

    five = rl.get("five_hour") if isinstance(rl.get("five_hour"), dict) else {}
    seven = rl.get("seven_day") if isinstance(rl.get("seven_day"), dict) else {}

    p5 = f"5h {fmt_pct_field(five)}%"
    p7 = f"7d {fmt_pct_field(seven)}%"

    rs = ""
    resets_at = as_finite_number(five.get("resets_at"))
    if resets_at is not None:
        try:
            fmt_time = datetime.fromtimestamp(math.floor(resets_at)).astimezone().strftime("%H:%M")
            rs = f" (resets at {fmt_time})"
        except (OSError, OverflowError, ValueError):
            pass

    return f"{p5}{rs} · {p7}{ctx_seg}"


def main():
    if hasattr(sys.stdin, "reconfigure"):
        sys.stdin.reconfigure(encoding="utf-8")
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    raw = sys.stdin.read().strip()
    try:
        data = json.loads(raw) if raw else {}
    except json.JSONDecodeError:
        data = {}

    config_dir = Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude").expanduser()
    cache_path = config_dir / "usage-rate-limits.json"
    print(render(data, cache_path=cache_path))


if __name__ == "__main__":
    main()
