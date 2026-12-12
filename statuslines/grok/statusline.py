#!/usr/bin/env python3
"""Grok CLI statusline modeled after the Antigravity statusline.

Reads Grok's statusline JSON payload from stdin for live context-window usage,
and caches plan quota from `grok usage --json` so state-triggered runs stay
instant while `refresh_interval` runs keep quota fresh.
"""

from datetime import datetime
import json
import math
import os
import shutil
import subprocess
import sys
import tempfile
import time


DEFAULT_CACHE_TTL_SECS = 300
DEFAULT_RETRY_BACKOFF_SECS = 60
USAGE_CMD_TIMEOUT_SECS = 6


def as_dict(value):
    return value if isinstance(value, dict) else {}


def as_finite_float(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    val = float(value)
    return val if math.isfinite(val) else None


def cache_path():
    override = os.environ.get("GROK_STATUSLINE_CACHE")
    if override:
        return os.path.expanduser(override)
    return os.path.join(os.path.expanduser("~"), ".grok", "statusline-usage-cache.json")


def find_grok_bin():
    override = os.environ.get("GROK_BIN")
    if override:
        return override
    found = shutil.which("grok")
    if found:
        return found
    fallback = os.path.join(os.path.expanduser("~"), ".local", "bin", "grok")
    if os.path.isfile(fallback) and os.access(fallback, os.X_OK):
        return fallback
    return None


def read_cache(path):
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def write_cache(path, payload):
    parent = os.path.dirname(os.path.abspath(path))
    try:
        os.makedirs(parent, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix=".statusline-cache-", dir=parent)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(payload, f)
            os.replace(tmp, path)
        except Exception:
            try:
                os.unlink(tmp)
            except OSError:
                pass
    except OSError:
        pass


def fetch_grok_usage(timeout=USAGE_CMD_TIMEOUT_SECS):
    grok_bin = find_grok_bin()
    if not grok_bin:
        return None
    try:
        proc = subprocess.run(
            [grok_bin, "usage", "--json"],
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0 or not proc.stdout.strip():
        return None
    try:
        data = json.loads(proc.stdout)
    except json.JSONDecodeError:
        return None
    return data if isinstance(data, dict) else None


def get_usage(trigger, now=None, ttl=DEFAULT_CACHE_TTL_SECS, retry_backoff=DEFAULT_RETRY_BACKOFF_SECS):
    if now is None:
        now = time.time()
    path = cache_path()
    cached = read_cache(path)
    cached_usage = cached.get("usage") if isinstance(cached.get("usage"), dict) else None
    fetched_at = as_finite_float(cached.get("fetched_at")) or 0.0
    next_retry_at = as_finite_float(cached.get("next_retry_at")) or 0.0

    should_fetch = trigger == "refresh_interval" or (
        (now - fetched_at) >= ttl and now >= next_retry_at
    )
    if not should_fetch:
        return cached_usage

    fresh = fetch_grok_usage()
    if fresh is not None:
        write_cache(path, {"fetched_at": now, "usage": fresh})
        return fresh

    # Preserve last good usage on failure, and back off retries for state-driven runs.
    write_cache(
        path,
        {
            "fetched_at": fetched_at,
            "next_retry_at": now + retry_backoff,
            "usage": cached_usage,
        },
    )
    return cached_usage


def fmt_reset(usage, now_local=None):
    local_dt = None
    reset_iso = usage.get("resetsAt")
    if isinstance(reset_iso, str) and reset_iso:
        try:
            dt = datetime.fromisoformat(reset_iso.replace("Z", "+00:00"))
            local_dt = dt.astimezone()
        except ValueError:
            pass
    if local_dt is None:
        reset_ms = as_finite_float(usage.get("resetsAtMs"))
        if reset_ms is not None:
            try:
                local_dt = datetime.fromtimestamp(reset_ms / 1000.0).astimezone()
            except (OSError, OverflowError, ValueError):
                pass
    if local_dt is None:
        return None

    if now_local is None:
        now_local = datetime.now().astimezone()
    if local_dt.date() == now_local.date():
        return local_dt.strftime("%H:%M")
    delta_days = (local_dt.date() - now_local.date()).days
    if 0 < delta_days <= 6:
        return local_dt.strftime("%a %H:%M")
    return local_dt.strftime("%b %d")


def color_remaining_pct(pct):
    p = round(max(0.0, min(100.0, pct)))
    code = "31" if p <= 15 else "33" if p <= 35 else "32"
    return f"\033[{code}m{p}%\033[0m"


def color_used_pct(pct):
    p = round(max(0.0, min(100.0, pct)))
    code = "31" if p >= 85 else "33" if p >= 65 else "32"
    return f"\033[{code}m{p}%\033[0m"


def fmt_tokens(n):
    n = max(0, int(round(n)))
    if n >= 1_000_000:
        mib = round(n / 1_048_576)
        if abs(n - mib * 1_048_576) < 1024:
            return f"{mib}M"
        val = f"{n / 1_000_000:.1f}".rstrip("0").rstrip(".")
        return f"{val}M"
    if n >= 1_000:
        return f"{round(n / 1000)}k"
    return str(n)


def fmt_context(cw):
    cw = as_dict(cw)
    used_pct = as_finite_float(cw.get("used_percentage"))
    win_size = as_finite_float(cw.get("context_window_size"))

    if used_pct is None and win_size and win_size > 0:
        ctx_toks = as_finite_float(cw.get("context_tokens"))
        if ctx_toks is not None:
            used_pct = (ctx_toks / win_size) * 100.0

    if used_pct is None and (win_size is None or win_size <= 0):
        return None
    if used_pct is not None and win_size and win_size > 0:
        return f"Context: {color_used_pct(used_pct)}/{fmt_tokens(win_size)}"
    if used_pct is not None:
        return f"Context: {color_used_pct(used_pct)}"
    return f"Context: {fmt_tokens(win_size)}"


def period_label(period):
    if not isinstance(period, str) or not period:
        return "Plan"
    p = period.lower()
    if p in ("5h", "session", "short", "rolling"):
        return "Session"
    if p in ("weekly", "week", "7d"):
        return "Weekly"
    if p in ("monthly", "month", "30d"):
        return "Monthly"
    if p in ("daily", "day", "24h"):
        return "Daily"
    return period.capitalize()


def fmt_usage(usage, now_local=None):
    if not isinstance(usage, dict):
        return "\033[2mUsage: waiting for quota…\033[0m"
    status = usage.get("status")
    used_pct = as_finite_float(usage.get("usedPercent"))
    if status != "ok" or used_pct is None:
        if isinstance(status, str) and status and status != "ok":
            return "\033[2mUsage: n/a\033[0m"
        return "\033[2mUsage: waiting for quota…\033[0m"

    label = period_label(usage.get("period"))
    rem = color_remaining_pct(100.0 - used_pct)
    reset = fmt_reset(usage, now_local=now_local)
    if reset:
        return f"{label}: {rem} left \033[2m(resets {reset})\033[0m"
    return f"{label}: {rem} left"


def render(data, usage, now_local=None):
    data = as_dict(data)
    parts = [fmt_usage(usage, now_local=now_local)]
    ctx_part = fmt_context(data.get("context_window"))
    if ctx_part:
        parts.append(ctx_part)
    return " | ".join(parts)


def main():
    raw = sys.stdin.read().strip()
    data = {}
    if raw:
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, dict):
                data = parsed
        except json.JSONDecodeError:
            pass

    trigger = data.get("trigger") if isinstance(data.get("trigger"), str) else "state"
    usage = get_usage(trigger)
    print(render(data, usage))


if __name__ == "__main__":
    main()
