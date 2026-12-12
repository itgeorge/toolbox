#!/usr/bin/env python3
"""Codex CLI MCP statusline provider modeled after the Antigravity statusline.

Displays:
  Line 1: Active model (+ reasoning level) and workspace path
  Line 2: Session/Weekly quota remaining with local reset times and Context usage
"""

from datetime import datetime
import json
import math
import os
import sys


URI = "ui://codex-statusline/footer"
TOOL = {
    "name": "statusline",
    "title": "Usage & Context",
    "description": "Show session/weekly quota remaining, reset times, and context window usage in the Codex footer.",
    "inputSchema": {"type": "object", "properties": {}},
    "_meta": {
        "openai/ui": {"entrypoints": [{"type": "statusline", "resourceUri": URI}]}
    },
}


def as_dict(value):
    return value if isinstance(value, dict) else {}


def as_finite_float(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    val = float(value)
    return val if math.isfinite(val) else None


def fmt_reset(resets_at, now_local=None):
    ts = as_finite_float(resets_at)
    if ts is None:
        return None
    try:
        local_dt = datetime.fromtimestamp(ts).astimezone()
    except (OSError, OverflowError, ValueError):
        return None
    if now_local is None:
        now_local = datetime.now().astimezone()
    if local_dt.date() == now_local.date():
        return local_dt.strftime("%H:%M")
    return local_dt.strftime("%a %H:%M")


def remaining_color(pct):
    if pct <= 15:
        return "red"
    if pct <= 35:
        return "yellow"
    return "green"


def used_color(pct):
    if pct >= 85:
        return "red"
    if pct >= 65:
        return "yellow"
    return "green"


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


def fmt_path(cwd):
    if not isinstance(cwd, str) or not cwd:
        return None
    home = os.path.expanduser("~")
    if home and home != "~":
        norm_cwd = os.path.normcase(cwd)
        norm_home = os.path.normcase(home)
        if norm_cwd == norm_home:
            return "~"
        seps = (os.sep, os.altsep) if os.altsep else (os.sep,)
        if norm_cwd.startswith(norm_home) and cwd[len(home):len(home) + 1] in seps:
            return "~" + cwd[len(home):]
    return cwd


def window_kind(window, slot):
    mins = as_finite_float(window.get("window_minutes"))
    if mins is not None and mins > 0:
        if mins <= 24 * 60:
            return "session"
        return "weekly"
    if slot == "primary":
        return "session"
    if slot == "secondary":
        return "weekly"
    return "other"


def fallback_window_label(window, slot):
    mins = as_finite_float(window.get("window_minutes"))
    if mins is not None and mins > 0:
        if mins >= 24 * 60 and mins % (24 * 60) == 0:
            return f"{int(mins // (24 * 60))}d"
        if mins >= 60 and mins % 60 == 0:
            return f"{int(mins // 60)}h"
        return f"{int(round(mins))}m"
    return slot.capitalize()


def pick_snapshot(rate_limits, model_name):
    if not isinstance(rate_limits, list):
        return None
    valid = [
        snap
        for snap in rate_limits
        if isinstance(snap, dict)
        and (
            isinstance(snap.get("primary_limit"), dict)
            or isinstance(snap.get("secondary_limit"), dict)
        )
    ]
    if not valid:
        return None

    m = (model_name or "").lower()
    if m:
        for snap in valid:
            limit_id = str(snap.get("limit_id") or "").lower()
            limit_name = str(snap.get("limit_name") or "").lower()
            if limit_id and limit_id != "codex" and (limit_id in m or m in limit_id):
                return snap
            if limit_name and limit_name != "codex" and (limit_name in m or m in limit_name):
                return snap

    for snap in valid:
        if str(snap.get("limit_id") or "").lower() == "codex":
            return snap

    return valid[0]


def pick_windows(rate_limits, model_name):
    snap = pick_snapshot(rate_limits, model_name)
    if not snap:
        return []
    windows = []
    for slot, key in (("primary", "primary_limit"), ("secondary", "secondary_limit")):
        win = snap.get(key)
        if isinstance(win, dict) and as_finite_float(win.get("used_percent")) is not None:
            windows.append((slot, win))
    order = {"session": 0, "weekly": 1, "other": 2}
    windows.sort(key=lambda item: (order[window_kind(item[1], item[0])], item[0]))
    return windows


_MODELS_CACHE = {"path": None, "mtime": None, "windows": {}}


def lookup_model_context_window(model):
    """Fall back to ~/.codex/models_cache.json before a thread's first turn."""
    model = as_dict(model)
    keys = []
    for k in (model.get("id"), model.get("display_name")):
        if isinstance(k, str) and k:
            keys.append(k.lower())
    if not keys:
        return None

    codex_home = os.path.expanduser(os.environ.get("CODEX_HOME") or "~/.codex")
    path = os.path.join(codex_home, "models_cache.json")
    try:
        mtime = os.path.getmtime(path)
    except OSError:
        return None

    if _MODELS_CACHE["path"] != path or _MODELS_CACHE["mtime"] != mtime:
        windows = {}
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
            for entry in data.get("models", []):
                if not isinstance(entry, dict):
                    continue
                cw = as_finite_float(entry.get("context_window"))
                if cw is None or cw <= 0:
                    continue
                for field in ("slug", "display_name"):
                    val = entry.get(field)
                    if isinstance(val, str) and val:
                        windows[val.lower()] = cw
        except (OSError, ValueError, TypeError):
            windows = {}
        _MODELS_CACHE.update({"path": path, "mtime": mtime, "windows": windows})

    for key in keys:
        if key in _MODELS_CACHE["windows"]:
            return _MODELS_CACHE["windows"][key]
    return None


def render_context(ctx, model=None):
    ctx = as_dict(ctx)
    used_pct = as_finite_float(ctx.get("used_percentage"))
    win_size = as_finite_float(ctx.get("context_window_size"))

    if (win_size is None or win_size <= 0) and model is not None:
        win_size = lookup_model_context_window(model)

    if used_pct is None and win_size and win_size > 0:
        used_toks = as_finite_float(ctx.get("used_tokens"))
        if used_toks is not None:
            used_pct = (used_toks / win_size) * 100.0
        else:
            # New thread before turn 1: show 0%/<window> just like Agy.
            used_pct = 0.0

    if used_pct is None and (win_size is None or win_size <= 0):
        return None

    if used_pct is not None:
        p = round(max(0.0, min(100.0, used_pct)))
        pct_node = {
            "type": "text",
            "props": {"color": used_color(p)},
            "children": [f"{p}%"],
        }
        if win_size and win_size > 0:
            return {
                "type": "text",
                "props": {"preserveWhitespace": True},
                "children": ["Context: ", pct_node, f"/{fmt_tokens(win_size)}"],
            }
        return {
            "type": "text",
            "props": {"preserveWhitespace": True},
            "children": ["Context: ", pct_node],
        }

    return {
        "type": "text",
        "props": {"preserveWhitespace": True},
        "children": [f"Context: {fmt_tokens(win_size)}"],
    }


def render_info_row(thread):
    model = as_dict(thread.get("model"))
    model_name = model.get("display_name") or model.get("id") or "Codex"
    reasoning = model.get("reasoning_level")
    service_tier = model.get("service_tier_display_name")
    cwd = fmt_path(as_dict(thread.get("workspace")).get("cwd"))

    model_children = [
        {"type": "text", "props": {"color": "status-model"}, "children": [str(model_name)]}
    ]
    if isinstance(reasoning, str) and reasoning:
        model_children.append(
            {"type": "text", "props": {"color": "status-metadata"}, "children": [f" ({reasoning})"]}
        )

    items = [
        {"type": "text", "props": {"preserveWhitespace": True}, "children": model_children}
    ]

    if isinstance(service_tier, str) and service_tier:
        items.append({"type": "text", "props": {"color": "status-metadata"}, "children": ["·"]})
        items.append({"type": "text", "props": {"color": "status-mode"}, "children": [service_tier]})

    if cwd:
        items.append({"type": "text", "props": {"color": "status-metadata"}, "children": ["·"]})
        items.append({"type": "text", "props": {"color": "status-path"}, "children": [cwd]})

    return {
        "type": "row",
        "props": {"gap": 1, "rowGap": 0, "wrap": "wrap"},
        "children": items,
    }


def render_usage_row(state, now_local=None):
    account = as_dict(state.get("account"))
    thread = as_dict(state.get("thread"))
    model = as_dict(thread.get("model"))
    model_name = model.get("display_name") or model.get("id") or ""

    windows = pick_windows(account.get("rate_limits"), model_name)
    ctx_node = render_context(as_dict(thread.get("usage")).get("context"), model=model)

    segments = []
    if not windows:
        segments.append(
            {
                "type": "text",
                "props": {"color": "status-metadata"},
                "children": ["Usage: waiting for quota…"],
            }
        )
    else:
        kinds = [window_kind(win, slot) for slot, win in windows]
        for slot, win in windows:
            kind = window_kind(win, slot)
            if kind == "session" and kinds.count("session") == 1:
                label = "Session"
            elif kind == "weekly" and kinds.count("weekly") == 1:
                label = "Weekly"
            else:
                label = fallback_window_label(win, slot)

            used_pct = as_finite_float(win.get("used_percent"))
            rem_pct = round(max(0.0, min(100.0, 100.0 - used_pct)))
            children = [
                f"{label}: ",
                {
                    "type": "text",
                    "props": {"color": remaining_color(rem_pct)},
                    "children": [f"{rem_pct}%"],
                },
                " left",
            ]
            reset = fmt_reset(win.get("resets_at"), now_local=now_local)
            if reset:
                children.extend(
                    [
                        " ",
                        {
                            "type": "text",
                            "props": {"color": "status-metadata"},
                            "children": [f"(resets {reset})"],
                        },
                    ]
                )
            segments.append(
                {
                    "type": "text",
                    "props": {"preserveWhitespace": True},
                    "children": children,
                }
            )

    if ctx_node is not None:
        segments.append(ctx_node)

    children = []
    for i, seg in enumerate(segments):
        if i > 0:
            children.append(
                {"type": "text", "props": {"color": "status-metadata"}, "children": ["|"]}
            )
        children.append(seg)

    return {
        "type": "row",
        "props": {"gap": 1, "rowGap": 0, "wrap": "wrap"},
        "children": children,
    }


def render(state, now_local=None):
    """Return the Codex statusline UI tree for this resource read's thread."""
    state = as_dict(state)
    thread = as_dict(state.get("thread"))
    return {
        "type": "col",
        "props": {"gap": 0},
        "children": [
            render_info_row(thread),
            render_usage_row(state, now_local=now_local),
        ],
    }


def respond(method, params):
    params = as_dict(params)
    if method == "initialize":
        return {
            "protocolVersion": "2025-06-18",
            "capabilities": {"tools": {}, "resources": {}},
            "serverInfo": {"name": "codex-statusline", "version": "1.0"},
        }
    if method == "ping":
        return {}
    if method == "tools/list":
        return {"tools": [TOOL]}
    if method == "tools/call":
        if params.get("name") != TOOL["name"]:
            raise ValueError("Unknown tool name")
        return {
            "content": [{"type": "text", "text": f"The statusline resource is {URI}."}]
        }
    if method == "resources/list":
        return {
            "resources": [
                {"name": "footer", "uri": URI, "mimeType": "application/json"}
            ]
        }
    if method == "resources/templates/list":
        return {"resourceTemplates": []}
    if method == "resources/read":
        if params.get("uri") != URI:
            raise ValueError("Unknown resource URI")
        meta = as_dict(params.get("_meta"))
        state = as_dict(meta.get("com.openai/codex-statusline-state"))
        return {
            "contents": [
                {
                    "uri": URI,
                    "mimeType": "application/json",
                    "text": json.dumps(render(state), ensure_ascii=False),
                }
            ]
        }
    raise KeyError(method)


def main():
    for line in sys.stdin.buffer:
        if not line.strip():
            continue
        reply = {"jsonrpc": "2.0", "id": None}
        try:
            request = json.loads(line)
            if not isinstance(request, dict) or not isinstance(
                request.get("method"), str
            ):
                reply["error"] = {"code": -32600, "message": "Invalid request"}
            elif "id" not in request:
                continue
            else:
                reply["id"] = request["id"]
                reply["result"] = respond(request["method"], request.get("params"))
        except json.JSONDecodeError:
            reply["error"] = {"code": -32700, "message": "Parse error"}
        except KeyError:
            reply["error"] = {"code": -32601, "message": "Method not found"}
        except (TypeError, ValueError, AttributeError):
            reply["error"] = {"code": -32602, "message": "Invalid parameters"}
        payload = (json.dumps(reply, ensure_ascii=False) + "\n").encode("utf-8")
        sys.stdout.buffer.write(payload)
        sys.stdout.buffer.flush()


if __name__ == "__main__":
    main()
