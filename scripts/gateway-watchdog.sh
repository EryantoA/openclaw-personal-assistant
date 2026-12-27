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
DEAD_WINDOW=400       # baris terminal-disconnect lebih baru dari ini = kanal masih mati
HOUR=3600
MAX_PER_HOUR=3        # batas restart per jam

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

reason=""
if [ "$age" -gt "$STALE_AFTER" ]; then
  # 1) gateway macet: log tidak bergerak
  reason="log gateway tidak bergerak ${age}s (${newest})"
else
  # 2) gateway hidup tapi kanal WhatsApp mati: health-monitor menulis
  #    "skipping restart, terminal-disconnect" tiap 5 menit dan tidak pernah memulihkan
  #    (terjadi 3 Des 2026 setelah Mac tidur karena layar ditutup, lalu reconnect time out)
  # peristiwa terakhir harus terminal-disconnect; "WhatsApp Web connected." sesudahnya = sudah pulih
  line=$(tail -n 3000 "$newest" 2>/dev/null | grep -E 'whatsapp:default.*skipping restart, terminal-disconnect|WhatsApp Web connected\.' | tail -n 1)
  [ -z "$line" ] && exit 0
  printf '%s' "$line" | grep -q 'terminal-disconnect' || exit 0
  ts=$(printf '%s' "$line" | sed -E 's/.*"time":"([0-9T:-]{19}).*/\1/')
  ev=$(date -j -f "%Y-%m-%dT%H:%M:%S" "$ts" +%s 2>/dev/null || echo 0)
  [ "$ev" -gt 0 ] && [ $((now - ev)) -le "$DEAD_WINDOW" ] || exit 0
  # logout sungguhan (401) tidak bisa diperbaiki restart: butuh link ulang oleh manusia
  if tail -n 3000 "$newest" | grep -q -E 'session logged out|status 401'; then
    say "kanal WhatsApp mati karena logout/401 - restart tidak menolong, butuh: openclaw channels login --channel whatsapp"
    exit 0
  fi
  reason="kanal WhatsApp mati (terminal-disconnect sejak $((now - ev))s lalu)"
fi

last=0
[ -f "$LAST_RESTART" ] && last=$(cat "$LAST_RESTART" 2>/dev/null || echo 0)
if [ $((now - last)) -lt "$MIN_BETWEEN" ]; then
  say "${reason}, tapi restart terakhir <${MIN_BETWEEN}s lalu - lewati"
  exit 0
fi

# batas per jam: cegah putaran restart tanpa akhir
HIST="${STATE_DIR}/restart-history"
touch "$HIST"
recent=$(awk -v n="$now" -v w="$HOUR" 'n-$1<w' "$HIST" | wc -l | tr -d ' ')
if [ "$recent" -ge "$MAX_PER_HOUR" ]; then
  say "${reason}, tapi sudah ${recent} restart dalam sejam - berhenti, butuh manusia"
  exit 0
fi
awk -v n="$now" -v w="$HOUR" 'n-$1<w' "$HIST" > "${HIST}.tmp" && mv "${HIST}.tmp" "$HIST"
echo "$now" >> "$HIST"

say "${reason} - kickstart -k ${LABEL}"
echo "$now" > "$LAST_RESTART"
launchctl kickstart -k "gui/$(id -u)/${LABEL}" >> "$OUT" 2>&1
say "kickstart selesai (exit $?)"
