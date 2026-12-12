#!/usr/bin/env python3
import json
import sys
from datetime import datetime, timedelta

def fmt_reset(bucket):
    reset_iso = bucket.get("reset_time")
    secs = bucket.get("reset_in_seconds")
    local_dt = None
    if isinstance(reset_iso, str) and reset_iso:
        try:
            dt = datetime.fromisoformat(reset_iso.replace("Z", "+00:00"))
            local_dt = dt.astimezone()
        except ValueError:
            pass
    if local_dt is None and secs is not None:
        local_dt = datetime.now().astimezone() + timedelta(seconds=float(secs))
    if local_dt is None:
        return None
    now_local = datetime.now().astimezone()
    if local_dt.date() == now_local.date():
        return local_dt.strftime("%H:%M")
    return local_dt.strftime("%a %H:%M")

def color_pct(frac):
    pct = round(max(0.0, min(1.0, frac)) * 100)
    code = "31" if pct <= 15 else "33" if pct <= 35 else "32"
    return f"\033[{code}m{pct}%\033[0m"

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
    if not isinstance(cw, dict):
        return None
    used_pct = cw.get("used_percentage")
    win_size = cw.get("context_window_size") or cw.get("total_tokens")

    if used_pct is None and win_size:
        used_toks = cw.get("used_tokens")
        if used_toks is None and (
            cw.get("total_input_tokens") is not None
            or cw.get("total_output_tokens") is not None
        ):
            used_toks = float(cw.get("total_input_tokens") or 0) + float(
                cw.get("total_output_tokens") or 0
            )
        if used_toks is not None:
            used_pct = (float(used_toks) / float(win_size)) * 100.0

    if used_pct is None and not win_size:
        return None
    if used_pct is not None and win_size:
        return f"Context: {color_used_pct(float(used_pct))}/{fmt_tokens(float(win_size))}"
    if used_pct is not None:
        return f"Context: {color_used_pct(float(used_pct))}"
    return f"Context: {fmt_tokens(float(win_size))}"

def bucket_kind(key):
    kl = key.lower()
    if any(t in kl for t in ("5h", "session", "short", "rolling")):
        return "session"
    if any(t in kl for t in ("week", "7d")):
        return "weekly"
    return "other"

def pick_buckets(quota, model_name):
    if isinstance(quota, dict) and isinstance(quota.get("buckets"), list):
        items = [
            (str(b.get("name", f"bucket-{i}")), b)
            for i, b in enumerate(quota["buckets"])
            if isinstance(b, dict)
        ]
    elif isinstance(quota, dict):
        items = [(k, v) for k, v in quota.items() if isinstance(v, dict)]
    else:
        return []

    active = [(k, v) for k, v in items if not v.get("disabled")]
    if not active:
        return []

    m = (model_name or "").lower()
    is_3p = any(t in m for t in ("claude", "gpt", "o1", "o3", "o4", "anthropic", "openai"))

    def matches_group(key):
        kl = key.lower()
        if is_3p:
            return any(t in kl for t in ("3p", "claude", "gpt", "anthropic", "openai"))
        return "gemini" in kl

    grouped = [item for item in active if matches_group(item[0])]
    chosen = grouped if grouped else active

    order = {"session": 0, "weekly": 1, "other": 2}
    chosen.sort(key=lambda item: (order[bucket_kind(item[0])], item[0].lower()))
    return chosen

def main():
    if hasattr(sys.stdin, "reconfigure"):
        sys.stdin.reconfigure(encoding="utf-8")
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    raw = sys.stdin.read().strip()
    if not raw:
        return
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        return

    model = data.get("model")
    model_name = (
        model.get("display_name") or model.get("id")
        if isinstance(model, dict)
        else str(model or "")
    )
    buckets = pick_buckets(data.get("quota"), model_name)
    ctx_part = fmt_context(data.get("context_window"))

    parts = []
    if not buckets:
        parts.append("\033[2mUsage: waiting for quota…\033[0m")
    else:
        kinds = [bucket_kind(k) for k, _ in buckets]
        for key, b in buckets:
            kind = bucket_kind(key)
            if kind == "session" and kinds.count("session") == 1:
                label = "Session"
            elif kind == "weekly" and kinds.count("weekly") == 1:
                label = "Weekly"
            else:
                label = key

            frac = b.get("remaining_fraction")
            if frac is not None:
                rem = color_pct(float(frac))
            elif b.get("remaining_amount") is not None:
                rem = str(b["remaining_amount"])
            else:
                rem = "?"

            reset = fmt_reset(b)
            if reset:
                parts.append(f"{label}: {rem} left \033[2m(resets {reset})\033[0m")
            else:
                parts.append(f"{label}: {rem} left")

    if ctx_part:
        parts.append(ctx_part)

    print(" | ".join(parts))

if __name__ == "__main__":
    main()
