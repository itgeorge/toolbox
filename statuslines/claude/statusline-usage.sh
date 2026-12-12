#!/bin/bash
# Status line: show plan usage; save rate_limits for the coordinator's monitor only when they change.
input=$(cat)
rl=$(printf '%s' "$input" | jq -c '.rate_limits // empty' 2>/dev/null)
F="${CLAUDE_CONFIG_DIR:-$HOME/.claude}/usage-rate-limits.json"
# Context-window segment ("X% / 1M"); empty (omitted) if fields are missing.
ctx=$(printf '%s' "$input" | jq -r '
  (.context_window.used_percentage) as $p | (.context_window.context_window_size) as $s
  | if ($p | type) == "number" and ($s | type) == "number" and $s > 0 then
      (if $s >= 1000000 then (($s / 1000000 * 10 | round / 10) | tostring) + "M"
       else (($s / 1000 | round) | tostring) + "k" end) as $w
      | "\($p | round)% / \($w)"
    else empty end' 2>/dev/null)
ctxseg=""
[ -n "$ctx" ] && ctxseg=" · $ctx"
if [ -n "$rl" ]; then
  if [ "$(jq -c '.rate_limits' "$F" 2>/dev/null)" != "$rl" ]; then
    printf '{"saved_at":%s,"rate_limits":%s}\n' "$(date +%s)" "$rl" > "$F.tmp" && mv "$F.tmp" "$F"
  fi
  { read -r ep; read -r p5; read -r p7; } < <(printf '%s' "$rl" | jq -r '
    (.five_hour.resets_at | if type == "number" then floor | tostring else "" end),
    "5h \(.five_hour.used_percentage // "?" | tostring | .[0:4])%",
    "7d \(.seven_day.used_percentage // "?" | tostring | .[0:4])%"')
  rs=""
  if [ -n "$ep" ]; then
    fmt_time=$(date -r "$ep" +%H:%M 2>/dev/null || date -d "@$ep" +%H:%M 2>/dev/null)
    [ -n "$fmt_time" ] && rs=" (resets at $fmt_time)"
  fi
  printf '%s%s · %s%s\n' "$p5" "$rs" "$p7" "$ctxseg"
else
  echo "usage: n/a$ctxseg"
fi
