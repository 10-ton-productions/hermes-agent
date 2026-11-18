#!/bin/sh
# Every 30 s (hermes-mcp-watchdog.timer): restart the MCP bridge when it stops answering, and page
# Dustin when the Hermes container itself is crash-looping (2026-10-27: a gate chmod on
# /opt/data/plugins crash-looped Hermes 288 times and nobody was told).
C=ff-hermes-ff-hermes-1
RS=/run/hermes-watchdog.restarts   # "<RestartCount> <epoch>" baseline, reset every 10 min
AL=/run/hermes-watchdog.alerted    # epoch of the last page; at most one per hour

# The alert goes host -> backlot-web directly, never through Hermes: Hermes is what is down.
page() {
  [ -f "$AL" ] && [ $(( $(date +%s) - $(cat "$AL") )) -lt 3600 ] && return 0
  p=$(printf '{"source":"hermes-watchdog","severity":"P1","title":"%s","body":"%s"}' "$1" "$2")
  r=$(docker exec -e P="$p" backlot-web node -e "fetch('http://localhost:8080/internal/alert',{method:'POST',headers:{'content-type':'application/json',authorization:'Bearer '+(process.env.BACKLOT_ALERT_TOKEN||'')},body:process.env.P}).then(r=>r.text().then(x=>console.log(r.status,x))).catch(e=>console.log(0,String(e)))" 2>&1)
  logger -t hermes-mcp-watchdog "paged: $1 -> $(echo "$r" | cut -c1-160)"
  case "$r" in 200*'"delivered":'[1-9]*) date +%s > "$AL";; esac
}

c=$(docker inspect -f '{{.RestartCount}}' "$C" 2>/dev/null)
if [ -n "$c" ]; then
  now=$(date +%s)
  set -- $(cat "$RS" 2>/dev/null)
  if [ -z "$1" ] || [ "$c" -lt "$1" ] || [ $(( now - $2 )) -ge 600 ]; then
    echo "$c $now" > "$RS"
  elif [ $(( c - $1 )) -ge 3 ]; then
    err=$(docker logs --tail 40 "$C" 2>&1 | grep -E 'Error|denied' | tail -1 | tr -d '"\\' | cut -c1-200)
    page "Hermes is crash-looping ($(( c - $1 )) restarts in $(( (now - $2) / 60 + 1 )) min)" "$err"
    echo "$c $now" > "$RS"
  fi
fi

up=$(systemctl show -p ActiveEnterTimestampMonotonic --value hermes-mcp-bridge)
now=$(cut -d. -f1 /proc/uptime)
[ $(( now - up/1000000 )) -lt 90 ] && exit 0
r=$(curl -sS -m 15 -X POST http://127.0.0.1:8788/mcp -H 'content-type: application/json' -H 'accept: application/json, text/event-stream' -d '{"jsonrpc":"2.0","id":1,"method":"tools/list"}' 2>/dev/null)
case "$r" in *'"tools"'*) exit 0;; esac
logger -t hermes-mcp-watchdog "unhealthy, restarting bridge: $(echo "$r" | cut -c1-120)"
systemctl restart hermes-mcp-bridge
