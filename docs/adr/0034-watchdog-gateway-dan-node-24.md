# Gateway OpenClaw dijaga watchdog launchd dan dijalankan di Node 24 LTS

Keputusan 3 Des 2026, sesudah bot grup WhatsApp diam dari 29 Nov sampai 3 Des.

Penyebab diam berlapis (rincian di memory "bot diam #6"): sesi WhatsApp Web macet (connected tetapi
tidak menerima pesan live; diperbaiki dengan logout + link ulang bersih), dan **gateway sendiri
macet dua kali pada 2 Des** (sekitar 15:07 dan 21:55). Pada kedua kejadian proses tetap hidup, log
berhenti, perintah `openclaw channels status` hanya menjawab "still starting", dan sampel proses
menunjukkan thread utama Node terkunci di `SiblingGroup::Disentangle` → `uv_rwlock_wrlock`
(deadlock saat menutup worker). `KeepAlive` launchd tidak menolong karena proses tidak mati, dan
cron penjaga kesehatan ikut mati karena berjalan di dalam gateway yang sama.

## Keputusan

- **Watchdog di luar gateway**: `scripts/gateway-watchdog.sh`, dijalankan LaunchAgent
  `ai.openclaw.watchdog` tiap 120 detik. Gateway sehat menulis log tiap ~10 detik; bila log
  `/tmp/openclaw/openclaw-*.log` tidak bergerak 180 detik, skrip menjalankan
  `launchctl kickstart -k gui/<uid>/ai.openclaw.gateway`. Pemulihan sekitar 3 menit tanpa manusia.
- **Pengaman watchdog**: jeda antar-jalan lebih dari 300 detik dianggap habis tidur dan hanya dicatat
  (log berhenti saat Mac tidur bukan kemacetan); maksimal satu restart per 10 menit; diam bila
  service tidak terpasang. Jejak di `~/Library/Logs/openclaw/watchdog.log`.
- **Gateway dipindah ke Node 24 LTS** (`/opt/homebrew/opt/node@24/bin/node`, dipasang lewat
  `openclaw gateway install --force --runtime-path`). Node 26 adalah rilis "Current" bukan LTS;
  OpenClaw mendukung `>=24.16 <25` atau `>=26.1`. Perintah `openclaw` di terminal tetap memakai
  `node` Homebrew (26.x), itu tidak masalah.

## Tambahan 3 Des 2026: kanal mati padahal gateway hidup

Beberapa jam sesudah watchdog dipasang bot diam lagi, dengan sebab lain: pukul 10:52 Mac masuk
**Clamshell Sleep** (layar ditutup; `pmset sleep 0` tidak menahan ini), koneksi WhatsApp time out
sesudah bangun, lalu health-monitor menulis `skipping restart, terminal-disconnect` tiap 5 menit
selama hampir 11 jam tanpa pernah memulihkan. Log gateway tetap bergerak, jadi pemeriksaan "log
macet" tidak melihatnya. Watchdog kini punya pemicu kedua: baris `terminal-disconnect` WhatsApp
yang peristiwa terakhirnya (tanpa `WhatsApp Web connected.` sesudahnya) berumur ≤ 400 detik → restart.
Pengaman tambahan: bila log memuat `session logged out` / `status 401` (butuh link ulang oleh
manusia) watchdog tidak merestart, hanya menulis pesan; maksimal 3 restart per jam.

Akar sebenarnya tidak diperbaiki skrip: selama layar tertutup Mac tidur dan bot tidak bisa menerima
pesan. Watchdog hanya mempercepat pulih (maks ±7 menit sesudah Mac bangun).

## Yang belum terbukti

Tidak ada issue Node atau OpenClaw yang cocok dengan deadlock ini, jadi dugaan "khusus Node 26"
**belum terbukti**. Pindah ke Node 24 menurunkan kemungkinan, bukan menjaminnya; watchdog adalah
jaring pengaman yang pasti bekerja. Bila macet terulang di Node 24, baca `watchdog.log` dan ambil
sampel proses (`sample <pid> 1`) sebelum restart berikutnya.

## Konsekuensi

- `brew install node@24` ikut memperbarui `simdjson` dan merusak biner Node 26 lama
  (`libsimdjson.34.dylib` hilang); diperbaiki dengan `brew reinstall node`. Kejadian serupa bisa
  terulang tiap `brew upgrade`: kalau `openclaw` gagal dengan `dyld: Library not loaded`, jalankan
  `brew reinstall node`.
- Salinan skrip yang dipakai launchd ada di `~/.openclaw/watchdog/`; mengubah skrip di repo tidak
  berlaku sebelum disalin ke sana.
- Cadangan konfigurasi service sebelum perubahan: `~/openclaw-backup-20261202-pre-update/service/`.
