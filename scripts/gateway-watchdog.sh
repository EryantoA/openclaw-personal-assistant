#!/bin/sh
# gateway-watchdog.sh — restart gateway OpenClaw yang macet (ADR-0034).
#
# Dipanggil launchd tiap 120 dtk. Gateway sehat menulis log tiap ~10 dtk
# (event-loop-health), jadi log yang berhenti bergerak = event loop macet
# (deadlock Node saat menutup worker, 2 Des 2026). KeepAlive launchd tidak
# menolong karena prosesnya tetap hidup.
#
# Pengaman:
#  - jeda antar-jalan > 300 dtk (Mac baru bangun dari tidur) -> hanya catat, beri
#    gateway satu siklus untuk menulis log lagi
#  - maksimal satu restart per 10 menit
#  - tidak berbuat apa-apa kalau service tidak terpasang/dimatikan sengaja

LABEL="${WATCHDOG_LABEL:-ai.openclaw.gateway}"
LOG_GLOB="${WATCHDOG_LOG_GLOB:-/tmp/openclaw/openclaw-*.log}"
STATE_DIR="${WATCHDOG_STATE_DIR:-${HOME}/.openclaw/watchdog}"
STATE="${STATE_DIR}/last-run"
LAST_RESTART="${STATE_DIR}/last-restart"
OUT="${WATCHDOG_OUT:-${HOME}/Library/Logs/openclaw/watchdog.log}"
STALE_AFTER=180       # detik tanpa tulisan log -> macet
SLEEP_GAP=300         # jeda antar-jalan di atas ini = habis tidur
MIN_BETWEEN=600       # jeda minimum antar restart

mkdir -p "$STATE_DIR" "$(dirname "$OUT")"
now=$(date +%s)
say() { printf '%s %s\n' "$(date '+%Y-%m-%d %H:%M:%S')" "$*" >> "$OUT"; }

prev=0
[ -f "$STATE" ] && prev=$(cat "$STATE" 2>/dev/null || echo 0)
echo "$now" > "$STATE"

# service tidak terpasang -> jangan ganggu
launchctl print "gui/$(id -u)/${LABEL}" >/dev/null 2>&1 || exit 0

# habis tidur/jeda panjang: beri waktu satu siklus
if [ "$prev" -gt 0 ] && [ $((now - prev)) -gt "$SLEEP_GAP" ]; then
  say "jeda $((now - prev))s sejak jalan terakhir (habis tidur?) - tunda pengecekan satu siklus"
  exit 0
fi

# log terbaru
newest=$(ls -t $LOG_GLOB 2>/dev/null | head -n 1)
if [ -z "$newest" ]; then
  exit 0
fi
mtime=$(stat -f %m "$newest" 2>/dev/null || echo 0)
age=$((now - mtime))
[ "$age" -le "$STALE_AFTER" ] && exit 0

last=0
[ -f "$LAST_RESTART" ] && last=$(cat "$LAST_RESTART" 2>/dev/null || echo 0)
if [ $((now - last)) -lt "$MIN_BETWEEN" ]; then
  say "log macet ${age}s tapi restart terakhir <${MIN_BETWEEN}s lalu - lewati"
  exit 0
fi

say "log gateway tidak bergerak ${age}s (${newest}) - kickstart -k ${LABEL}"
echo "$now" > "$LAST_RESTART"
launchctl kickstart -k "gui/$(id -u)/${LABEL}" >> "$OUT" 2>&1
say "kickstart selesai (exit $?)"
