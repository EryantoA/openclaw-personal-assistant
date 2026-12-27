#!/usr/bin/env python3
"""
catat.py — satu-satunya jalan bot menulis transaksi ke data/bills.csv.

Bot dulu menulis baris CSV dengan tangan (tool Edit/Write). Hasilnya: no_resi karangan
(`SS-20SEP-SOCK`), `waktu` kosong, dan — begitu `waktu` mulai diisi — baris 13 kolom karena
model menyalin pola `,,,,` dari baris lama. Skrip ini mengambil alih semua yang mekanis:
waktu default, no_resi (resi.py), cek duplikat dua lapis, validasi, dan penulisan 12 kolom.

Masukan: satu objek JSON di stdin = SATU transaksi (satu no_resi), boleh banyak item. Agen yang
exec-nya menolak pengalihan (jalur Relay, ADR-0023) memakai `--json '<JSON satu baris>'` sebagai
ganti stdin; apostrof di dalam JSON ditulis \\u0027:

    python3 scripts/catat.py <<'EOF'
    {"tanggal": "2026-09-21", "tipe": "pengeluaran", "channel": "whatsapp", "pencatat": "Eryanto",
     "waktu": "14:30", "no_resi": "STRUK-000123", "catatan": "via GoPay",
     "items": [{"kategori": "food", "item": "Nasi goreng - Warung Ani", "jumlah": 25000}]}
    EOF

  Wajib : tanggal, tipe, channel, pencatat, items[].kategori, items[].item, items[].jumlah
  Opsional: waktu (default jam sekarang), no_resi (default resi.py --gen), catatan (per
            transaksi, bisa ditimpa per item), akun_tujuan (hanya tipe=transfer)
  akun  : wajib untuk tanggal sejak cutover bila fitur Akun aktif (ADR-0035)
  Transfer: tipe=transfer + kategori=transfer + akun + akun_tujuan wajib.

Opsi:
  --paksa   Lewati Lapis 2 (tanggal+waktu+jumlah dsb.). Hanya setelah pengguna menegaskan itu
            transaksi baru. Lapis 1 (no_resi sama persis) tidak pernah bisa dilewati.
  --uji     Validasi + cek duplikat saja, tidak menulis.

Keluaran / exit code:
  0  "OK tersimpan ..." lalu baris CSV yang ditulis (atau "OK lolos ..." dengan --uji)
  1  "DUPLICATE ..." — tidak ditulis
  2  "ERROR ..." — masukan tidak valid, tidak ditulis
"""

# Cron memakai /usr/bin/python3 3.9 — lihat catatan yang sama di resi.py.
from __future__ import annotations

import argparse
import csv
import io
import json
import sys
from datetime import date, datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import buku_kas  # noqa: E402
import duplikat  # noqa: E402
import rekonsiliasi as rekon  # noqa: E402
import resi  # noqa: E402
from validasi import Tolak, cek_akun_terisi, cek_baris, kategori_sah, kunci_berkas  # noqa: E402

KUNCI_TX = {"tanggal", "tipe", "channel", "pencatat", "items", "waktu", "no_resi", "catatan",
            "akun", "akun_tujuan"}
KUNCI_ITEM = {"kategori", "item", "jumlah", "catatan"}

CONTOH = (
    'Contoh masukan yang benar:\n'
    '{"tanggal": "2026-09-21", "tipe": "pengeluaran", "channel": "whatsapp", "pencatat": "Eryanto",\n'
    ' "akun": "<nama dari data/akun.json>",\n'
    ' "items": [{"kategori": "food", "item": "Nasi goreng - Warung Ani", "jumlah": 25000}]}'
)
# Model yang menerima ERROR lalu tetap membalas "sudah dicatat" pernah terjadi (21 Sep 2026,
# resi karangan TESTBOT-21SEP). Kalimat ini ikut dicetak supaya tidak bisa terlewat.
TIDAK_TERSIMPAN = ("TIDAK ADA YANG DISIMPAN. Jangan membalas bahwa transaksi sudah dicatat; "
                   "perbaiki lalu jalankan lagi, atau sampaikan ke pengguna apa adanya.")


def susun_baris(tx: dict, sekarang: datetime) -> list[dict]:
    """Validasi transaksi dan kembalikan baris-baris 12 kolom (no_resi belum diisi bila kosong)."""
    asing = sorted(set(tx) - KUNCI_TX)
    if asing:
        raise Tolak(f"kunci tidak dikenal {asing}; kunci yang sah: {sorted(KUNCI_TX)}")
    dasar = {f: tx.get(f) for f in ("tanggal", "tipe", "channel", "pencatat", "akun", "akun_tujuan",
                                     "no_resi")}
    dasar["waktu"] = str(tx.get("waktu") or "").strip() or sekarang.strftime("%H:%M")

    items = tx.get("items")
    if not isinstance(items, list) or not items:
        raise Tolak("`items` harus daftar berisi minimal satu item")
    sah = kategori_sah()
    baris = []
    for i, it in enumerate(items, 1):
        if not isinstance(it, dict):
            raise Tolak(f"item {i} harus objek {{kategori, item, jumlah}}")
        asing = sorted(set(it) - KUNCI_ITEM)
        if asing:
            raise Tolak(f"item {i}: kunci tidak dikenal {asing}; kunci yang sah: {sorted(KUNCI_ITEM)}")
        baris.append(cek_baris({**dasar,
                                "kategori": it.get("kategori"),
                                "item": it.get("item"),
                                "jumlah": it.get("jumlah"),
                                "catatan": it.get("catatan", tx.get("catatan"))},
                               sah, awalan=f"item {i}: "))
    return baris


def catat(tx: dict, paksa: bool = False, uji: bool = False, sekarang: datetime | None = None,
          rekonsiliasi: bool = False, akun_wajib: bool = True) -> tuple[int, str]:
    """`akun_wajib=False`: hanya untuk sheets_sync.py — baris Sheets yang ditolak hilang dari
    Sheet, terlalu mahal untuk Akun yang masih bisa dilengkapi (ADR-0035).
    `rekonsiliasi`: hanya untuk scripts/rekonsiliasi.py tutup — satu-satunya jalan yang boleh
    memakai kategori Selisih Rekonsiliasi (ADR-0027)."""
    try:
        baris = susun_baris(tx, sekarang or datetime.now())
    except Tolak as e:
        return 2, f"ERROR {e}"
    if not rekonsiliasi and any(buku_kas.selisih_rekonsiliasi(b) for b in baris):
        return 2, (f"ERROR kategori {buku_kas.KATEGORI_REKONSILIASI} hanya dibuat lewat "
                   "scripts/rekonsiliasi.py tutup (ADR-0027); pilih kategori lain")

    path = resi.BILLS_CSV
    # Dua pesan WhatsApp bersamaan (atau buku.py) tidak saling menimpa
    with kunci_berkas(path), open(path, "a+", encoding="utf-8", newline="") as f:
        f.seek(0)
        isi = f.read()
        ada = list(csv.DictReader(io.StringIO(isi)))

        if not baris[0]["no_resi"]:
            resi_baru = resi.gen_resi(ada, date.fromisoformat(baris[0]["tanggal"]))
            for b in baris:
                b["no_resi"] = resi_baru

        pesan = duplikat.cek(baris, ada, paksa)
        if pesan:
            return 1, pesan
        if akun_wajib:  # sesudah cek duplikat: transaksi yang sudah tercatat tidak perlu ditanya Akunnya
            try:
                cek_akun_terisi(baris[0])
            except Tolak as e:
                return 2, f"ERROR {e}"
        awas = rekon.peringatan_dari_berkas(path, [], baris)
        if uji:
            return 0, "\n".join([f"OK lolos cek (tidak ditulis): no_resi {baris[0]['no_resi']} "
                                 f"| label {resi.label_resi(baris[0]['no_resi'])} | waktu {baris[0]['waktu']} "
                                 f"| tanggal {baris[0]['tanggal']} | pencatat {baris[0]['pencatat']}"
                                 f"{_arah(baris[0])}", *awas])

        # Ikuti akhir baris yang sudah dipakai file (bills.csv saat ini CRLF) supaya tidak campur
        eol = "\r\n" if "\r\n" in isi else "\n"
        out = io.StringIO()
        w = csv.DictWriter(out, fieldnames=resi.COLUMNS, lineterminator=eol)
        if not isi.strip():
            w.writeheader()
        elif not isi.endswith("\n"):
            out.write(eol)
        for b in baris:
            w.writerow(b)
        f.write(out.getvalue())

    ditulis = out.getvalue().strip().splitlines()
    ditulis = [l for l in ditulis if not l.startswith("tanggal,")]
    return 0, (f"OK tersimpan {len(baris)} baris | no_resi {baris[0]['no_resi']} | "
               f"label {resi.label_resi(baris[0]['no_resi'])} | "
               f"waktu {baris[0]['waktu']} | tanggal {baris[0]['tanggal']} | "
               f"pencatat {baris[0]['pencatat']}{_arah(baris[0])}\n" + "\n".join(ditulis + awas))


def _arah(b: dict) -> str:
    """Ekor keluaran OK: label baris nama, arah uang (ADR-0019), dan Akun (ADR-0035) untuk
    Pratinjau dan balasan. Akun transfer sudah ada di arahnya."""
    akun = f" | akun {b['akun']}" if b["akun"] and b["tipe"] != "transfer" else ""
    return f" | nama_label {resi.label_nama(b)} | arah {resi.arah_tampil(b)}{akun}"


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description="Catat satu transaksi (JSON di stdin atau --json) ke bills.csv")
    p.add_argument("--paksa", action="store_true", help="Lewati cek duplikat Lapis 2")
    p.add_argument("--uji", action="store_true", help="Validasi + cek duplikat saja")
    p.add_argument("--json", help="Transaksi sebagai argumen, menggantikan stdin (untuk agen "
                                  "yang tidak boleh memakai pengalihan; apostrof ditulis \\u0027)")
    args = p.parse_args(argv)
    try:
        tx = json.loads(args.json if args.json is not None else sys.stdin.read())
    except json.JSONDecodeError as e:
        kode, pesan = 2, f"ERROR JSON tidak valid: {e}"
    else:
        if isinstance(tx, dict):
            kode, pesan = catat(tx, paksa=args.paksa, uji=args.uji)
        else:
            kode, pesan = 2, "ERROR masukan harus satu objek JSON (satu transaksi)"
    print(pesan)
    if kode == 2:
        print(CONTOH)
    if kode != 0:
        print(TIDAK_TERSIMPAN)
    return kode


if __name__ == "__main__":
    sys.exit(main())
