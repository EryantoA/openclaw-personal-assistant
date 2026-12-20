#!/usr/bin/env python3
"""Penjaga kesehatan gateway — supaya kegagalan tidak lagi senyap.

    python3 scripts/periksa-kesehatan.py            # periksa & cetak saja (aman)
    python3 scripts/periksa-kesehatan.py --kirim    # kirim peringatan kalau ada masalah
    python3 scripts/periksa-kesehatan.py --paksa    # abaikan peredam ulangan
    python3 scripts/periksa-kesehatan.py --uji-kirim  # buktikan jalur kirim hidup

KENAPA ADA. Pada 21 Agustus 2026 OAuth `claude-cli` berhenti bisa disegarkan.
Akibatnya SETIAP giliran agent gagal — termasuk pencatatan bill-tracker lewat
WhatsApp — dan `cek_budget_malam` berstatus `error` selama dua hari **tanpa
mengabari siapa pun**. Cron yang gagal hanya mencatat error di dirinya sendiri.
Ini persis kelas kegagalan yang ADR-0009 tulis untuk dihindari, muncul lagi di
tempat lain.

PRINSIP: penjaga ini TIDAK BOLEH butuh model. Ia hanya membaca status dan
mengirim lewat `openclaw message send`, yang berjalan lewat channel plugin
Gateway — jadi ia justru hidup saat model mati. Kalau penjaga ini butuh model,
ia akan ikut mati bersama hal yang seharusnya ia laporkan.

BATASNYA, dan ini harus jujur disebut: penjaga ini berjalan DI DALAM Gateway.
Kalau Gateway sendiri mati total, ia ikut mati dan tidak ada yang mengabari.
Sinyal cadangan untuk kasus itu adalah `backup_harian` — kalau berkas backup
harian berhenti bertambah, Gateway-nya yang bermasalah.
"""
import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

AKAR = Path(__file__).resolve().parent.parent
BILLS = AKAR / "data" / "bills.csv"
AKUN = AKAR / "data" / "akun.json"                    # ada + lengkap = fitur Akun aktif (ADR-0028)
JEJAK = AKAR / "data" / "kesehatan-terakhir.json"
CONFIG_SHEETS = AKAR / "data" / "sheets.json"          # ada = sinkron Google Sheets dipakai
STATUS_SHEETS = AKAR / "data" / "sheets-status.json"   # ditulis scripts/sinkron-sheets.py
OPENCLAW_JSON = Path.home() / ".openclaw" / "openclaw.json"
TUJUAN_JSON = AKAR / "data" / "tujuan.json"            # ID Telegram pemilik, di luar git (ADR-0023)
AUTH_DB = Path.home() / ".openclaw" / "agents" / "main" / "agent" / "openclaw-agent.sqlite"

CRON_MANDEK_JAM = 3        # cron dianggap mandek kalau lewat jadwal sekian jam
BILLS_DIAM_HARI = 3        # buku kas tidak bertambah sekian hari = mencurigakan
SHEETS_MANDEK_JAM = 3      # sinkron Sheets tak pernah sukses sekian jam = perlu dilihat manusia
REDAM_JAM = 12             # jangan ulangi peringatan yang sama sebelum sekian jam
KIRIM_COBA = 3             # kirim WA gagal acak ±23% (6–21 Sep 2026) walau channel "connected"
KIRIM_JEDA = 60            # detik antar percobaan
WA_TUNGGU = 30             # detik sebelum memastikan kanal WhatsApp benar-benar putus
JUDUL_WA_MATI = "WhatsApp bot TERPUTUS"
NAMA_SENDIRI = "penjaga_kesehatan"  # nama job cron penjaga ini sendiri


def jalankan(argv, timeout=25):
    try:
        p = subprocess.run(argv, capture_output=True, text=True, timeout=timeout)
        return p.returncode, p.stdout, p.stderr
    except Exception as e:  # noqa: BLE001
        return 1, "", str(e)


def waktu(ms):
    return datetime.fromtimestamp(ms / 1000) if ms else None


# ── Pemeriksaan ───────────────────────────────────────────────────────────
def periksa_cron():
    masalah = []
    kode, keluaran, galat = jalankan(["openclaw", "cron", "list", "--json"])
    if kode != 0:
        return [("KRITIS", "Tidak bisa membaca daftar cron", (galat or keluaran).strip()[:200])]
    try:
        jobs = json.loads(keluaran)["jobs"]
    except Exception as e:  # noqa: BLE001
        return [("KRITIS", "Keluaran cron list tidak terbaca", str(e))]

    sekarang = datetime.now()
    for j in jobs:
        nama = j.get("name", "?")
        if nama == NAMA_SENDIRI:
            # Run yang sedang berjalan ini sudah bukti penjaga hidup; kegagalan run
            # sebelumnya bukan sesuatu yang bisa ditindak pemilik. Dulu ini muncul sebagai
            # "penjaga_kesehatan GAGAL — tanpa keterangan" padahal semuanya sudah sehat
            # (21 Sep 2026 21:00). Pesan yang gagal terkirim tidak hilang: catat() hanya
            # jalan setelah terkirim, jadi run ini mengirimnya ulang.
            continue
        if not j.get("enabled", True):
            masalah.append(("PERINGATAN", f"Cron '{nama}' nonaktif", "Sengaja dimatikan?"))
            continue
        if j.get("lastRunStatus") == "error":
            err = (j.get("lastRunError") or "").strip()
            kapan = waktu(j.get("lastRunAtMs"))
            masalah.append((
                "KRITIS",
                f"Cron '{nama}' GAGAL" + (f" ({kapan:%d %b %H:%M})" if kapan else ""),
                err[:220] or "tanpa keterangan",
            ))
        nr = waktu(j.get("nextRunAtMs"))
        lr = waktu(j.get("lastRunAtMs"))
        if nr and nr < sekarang - timedelta(hours=CRON_MANDEK_JAM):
            masalah.append((
                "KRITIS",
                f"Cron '{nama}' MANDEK",
                f"jadwal berikutnya {nr:%d %b %H:%M} sudah lewat "
                f"{int((sekarang - nr).total_seconds() // 3600)} jam; "
                f"terakhir jalan {lr:%d %b %H:%M}" if lr else "belum pernah jalan",
            ))
    return masalah


def profil_oauth():
    """Masa berlaku profil OAuth, dibaca sesegar mungkin.

    `openclaw models auth list` memaksa Gateway membaca ulang kredensial dari
    keychain Claude CLI, jadi angkanya kondisi sekarang. Membaca sqlite langsung
    lebih murah tapi bisa BASI: 22 Agu 2026 simpanan itu masih menyimpan catatan
    kedaluwarsa 01 Agu padahal token di keychain sudah disegarkan — pembacaan
    lewat CLI-lah yang menyamakannya. Sqlite cuma dipakai kalau CLI gagal.
    """
    kode, keluaran, _ = jalankan(["openclaw", "models", "auth", "list"])
    if kode == 0:
        hasil = []
        for nama, jenis, iso in re.findall(
            r"^-\s*(\S+)\s*\[([^;\]]+);\s*expires\s+(\S+)\]", keluaran, re.M
        ):
            if "oauth" not in jenis:
                continue
            try:
                exp = datetime.fromisoformat(iso.replace("Z", "+00:00")).timestamp() * 1000
            except ValueError:
                continue
            hasil.append((nama, exp))
        if hasil:
            return hasil

    if not AUTH_DB.exists():
        return []
    kode, keluaran, _ = jalankan(["sqlite3", str(AUTH_DB), "select * from auth_profile_store;"])
    if kode != 0:
        return []
    hasil = []
    for potong in re.findall(r"\{.*\}", keluaran):
        try:
            d = json.loads(potong)
        except Exception:  # noqa: BLE001
            continue
        for nama, p in (d.get("profiles") or {}).items():
            if p.get("type") == "oauth" and p.get("expires"):
                hasil.append((nama, p["expires"]))
    return hasil


def login_claude():
    """True/False dari `claude auth status`; None kalau tidak bisa dipastikan.

    Hanya membaca kredensial lokal (±0,3 detik, tanpa jaringan), jadi tidak menyentuh model.
    """
    kode, keluaran, _ = jalankan(["claude", "auth", "status", "--json"])
    if kode != 0 and not keluaran.strip():
        return None
    try:
        nilai = json.loads(keluaran).get("loggedIn")
    except Exception:  # noqa: BLE001
        return None
    return nilai if isinstance(nilai, bool) else None


def periksa_oauth():
    """Login Claude yang benar-benar mati — bukan token akses yang sekadar habis.

    TIDAK ADA peringatan dini di sini, dan itu disengaja. Token akses OAuth cuma
    hidup hitungan jam lalu disegarkan sendiri, jadi ambang "hampir habis" dalam
    satuan hari akan menyala pada SETIAP pemeriksaan yang sehat — persis
    peringatan palsu yang ADR-0011 bilang mematikan kepercayaan.

    "Sudah lewat masa berlaku" saja juga belum cukup: token baru disegarkan saat
    dipakai, jadi bot yang menganggur beberapa jam selalu tampak kedaluwarsa
    (21 Sep 2026: tercatat habis 21:06, padahal satu giliran agent langsung
    menyegarkannya). Karena itu token yang lewat baru dilaporkan kalau
    `claude auth status` juga bilang loggedIn:false — keadaan 21 Sep siang, saat
    login memang mati. Kalau status login tidak bisa dibaca, laporkan saja:
    lebih baik satu peringatan salah daripada login mati yang tak terkabar.
    """
    sekarang = time.time() * 1000
    lewat_semua = [(nama, exp) for nama, exp in profil_oauth() if exp < sekarang]
    if not lewat_semua:
        return []
    login = login_claude()
    if login is True:
        return []  # cuma menganggur; token disegarkan saat bot dipakai lagi

    masalah = []
    for nama, exp in lewat_semua:
        lewat = (sekarang - exp) / 86400000
        kapan = waktu(exp)
        sebab = ("`claude auth status` → loggedIn: false" if login is False
                 else "status login tidak bisa dibaca")
        masalah.append((
            "KRITIS",
            f"Login Claude MATI ('{nama}')",
            f"token habis {kapan:%d %b %Y %H:%M} "
            f"({'kurang dari sehari' if lewat < 1 else f'{int(lewat)} hari'} lalu), {sebab}. "
            f"Bot tidak bisa membalas chat. Login ulang: `claude auth login`, lalu "
            f"`openclaw models auth login --provider anthropic --method cli --set-default`.",
        ))
    return masalah


def periksa_bills():
    """Buku kas yang berhenti bertambah = gejala jalur WhatsApp mati."""
    if not BILLS.exists():
        return [("PERINGATAN", "bills.csv tidak ditemukan", str(BILLS))]
    try:
        baris = BILLS.read_text(encoding="utf-8").strip().split("\n")
        kolom = baris[0].split(",")
        i = kolom.index("tanggal")
        tanggal = sorted(b.split(",")[i] for b in baris[1:] if b.strip())
        terakhir = datetime.strptime(tanggal[-1], "%Y-%m-%d")
    except Exception as e:  # noqa: BLE001
        return [("PERINGATAN", "bills.csv tidak terbaca", str(e)[:120])]
    diam = (datetime.now() - terakhir).days
    if diam >= BILLS_DIAM_HARI:
        return [("PERINGATAN", f"Buku kas diam {diam} hari",
                 f"transaksi terakhir {terakhir:%d %b %Y}. Kalau biasanya tiap hari, "
                 f"ini gejala jalur WhatsApp mati — bukan cuma sepi.")]
    return []


def periksa_sheets(sekarang=None):
    """Sinkron Google Sheets yang berhenti sukses. Dibaca dari berkas status saja (tanpa model,
    tanpa memanggil skrip lain): kegagalan sesaat tidak mengusik, tetapi sukses terakhir yang
    lewat ambang — gagal, ditolak, atau tak pernah jalan — dilaporkan beserta sebab terakhirnya.
    Tidak pernah melempar: berkas status yang aneh dilaporkan, bukan membungkam pemeriksaan lain."""
    if not CONFIG_SHEETS.exists():
        return []  # sinkron Sheets belum dipakai
    sekarang = sekarang or datetime.now()
    judul = "Sinkron Google Sheets mandek"
    try:
        st = json.loads(STATUS_SHEETS.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return [("PERINGATAN", judul, "belum pernah jalan; data/sheets.json ada tetapi "
                                      "data/sheets-status.json belum terbentuk (cron terdaftar?)")]
    except Exception as e:  # noqa: BLE001
        return [("PERINGATAN", "Status sinkron Google Sheets bermasalah",
                 f"berkas status tidak terbaca ({str(e)[:100]})")]
    try:
        hasil = st.get("hasil", "?")
        if hasil == "sukses":
            sebab = ("tidak ada sinkron baru yang tercatat — cron tidak jalan atau sinkron macet "
                     "(dilewati terus)? Kalau Mac baru bangun dari tidur, sinkron menyusul dalam 15 menit")
        else:
            sebab = f"percobaan terakhir {hasil}: {st.get('pesan') or '-'}"
        sukses = datetime.fromisoformat(st["waktu_sukses"]) if st.get("waktu_sukses") else None
        if sukses is None:
            return [("PERINGATAN", judul, f"belum pernah sukses; {sebab}")]
        umur = sekarang - sukses
        if umur < timedelta(minutes=-5):
            return [("PERINGATAN", judul, f"waktu sukses terakhir ({sukses:%d %b %H:%M}) ada di masa depan; "
                                          "jam sistem salah?")]
        if umur > timedelta(hours=SHEETS_MANDEK_JAM):
            return [("PERINGATAN", judul, f"sukses terakhir {sukses:%d %b %H:%M} "
                                          f"({int(umur.total_seconds() // 3600)} jam lalu); {sebab}")]
    except Exception as e:  # noqa: BLE001  bentuk berkas salah: tipe, zona waktu, bukan objek
        return [("PERINGATAN", "Status sinkron Google Sheets bermasalah",
                 f"isi berkas status tidak terbaca ({type(e).__name__}: {str(e)[:80]})")]
    return []


def periksa_akun():
    """Konsistensi Akun: Saldo Bersama per hari sebelum cutover masih sama dengan angka di
    data/akun.json, dan jumlah semua saldo_awal sama dengan angka itu.

    Menghapus atau mengubah transaksi bertanggal sebelum cutover menggeser Saldo Bersama itu
    diam-diam. 10 Nov 2026 penghapusan satu transaksi dobel membuat `akun.py --cek` gagal, dan baru ketahuan karena kebetulan dicek manual.

    PENGECUALIAN ADR-0011 yang disengaja: ini satu-satunya pemeriksaan yang mengimpor skrip lain
    (akun.py -> buku_kas.py -> resi.py, periode.py). Menghitung Saldo Bersama sendiri berarti
    menyalin aturan uang (cara membaca jumlah, Saldo Awal, Transfer) dan bisa berbeda hasil
    dengan `akun.py --cek` — penjaga yang membunyikan alarm yang tak bisa dicocokkan pemiliknya.
    Modul-modul itu murni membaca CSV (tanpa model, jaringan, atau proses), dan impornya ada di
    DALAM fungsi ini serta dibungkus: kalau rusak, yang muncul satu peringatan di sini, sedangkan
    pemeriksaan lain tetap jalan dan penjaga tetap mengirim.
    """
    if not AKUN.exists():
        return []  # fitur Akun belum dipakai
    cek = "Cek: `python3 scripts/akun.py --cek`"
    try:
        if str(AKAR / "scripts") not in sys.path:
            sys.path.insert(0, str(AKAR / "scripts"))
        import akun  # noqa: PLC0415  sengaja di sini, lihat docstring
        cfg = json.loads(AKUN.read_text(encoding="utf-8"))
        if not akun.aktif(cfg):
            return []  # saldo_awal belum lengkap: belum ada yang bisa diperiksa
        ok, pesan = akun.periksa(akun.buku_kas.muat(BILLS), cfg)
    except Exception as e:  # noqa: BLE001  data/skrip rusak tidak boleh membungkam penjaga
        return [("PERINGATAN", "Pemeriksaan Akun tidak bisa jalan",
                 f"{type(e).__name__}: {str(e)[:100]}. {cek}")]
    if ok:
        return []
    rinci = " ".join(m.replace("⚠️", "").strip() for m in pesan)
    return [("PERINGATAN", "Akun tidak konsisten dengan Saldo Bersama",
             f"{rinci} {cek}")]


def periksa_whatsapp():
    """Kanal WhatsApp yang logout atau putus. Pada 17 Des 2026 sesinya dicabut dan bot diam tiga
    hari tanpa kabar. Putus sesaat itu biasa (Mac baru bangun), jadi dipastikan dua kali; logout
    tidak pulih sendiri, jadi langsung dilaporkan."""
    for percobaan in range(2):
        if percobaan:
            time.sleep(WA_TUNGGU)
        kode, keluaran, galat = jalankan(["openclaw", "channels", "status", "--json"])
        try:
            if kode != 0:
                raise ValueError((galat or keluaran).strip()[:150] or f"kode keluar {kode}")
            wa = json.loads(keluaran)["channels"].get("whatsapp")
            if not wa or not wa.get("configured") or wa.get("enabled") is False:
                return []  # kanal WhatsApp tidak dipakai
            if wa.get("healthState") == "logged-out" or not wa.get("linked"):
                return [("KRITIS", JUDUL_WA_MATI,
                         "sesi logout, bot tidak menerima pesan. Tautkan ulang di Mac: "
                         "openclaw channels login --channel whatsapp (scan QR dari HP bot)")]
            if wa.get("connected"):
                return []
        except Exception as e:  # noqa: BLE001
            return [("PERINGATAN", "Status WhatsApp tidak terbaca", str(e)[:200])]
    return [("KRITIS", JUDUL_WA_MATI,
             f"tidak tersambung: {wa.get('lastError') or wa.get('healthState') or 'tanpa keterangan'}. "
             "Coba: openclaw gateway restart")]


# ── Peredam ulangan ───────────────────────────────────────────────────────
def sidik(masalah):
    inti = "|".join(f"{t}:{j}" for t, j, _ in sorted(masalah))
    return hashlib.sha256(inti.encode()).hexdigest()[:16]


def boleh_kirim(s, paksa):
    if paksa:
        return True
    try:
        j = json.loads(JEJAK.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return True
    if j.get("sidik") != s:
        return True  # masalahnya berubah -> layak dikabari lagi
    return (time.time() - j.get("ts", 0)) > REDAM_JAM * 3600


def catat(s):
    JEJAK.write_text(json.dumps({"sidik": s, "ts": time.time(),
                                 "waktu": datetime.now().isoformat(timespec="seconds")},
                                indent=2), encoding="utf-8")


# ── Pengiriman ────────────────────────────────────────────────────────────
def tujuan_baku():
    """Telegram dari data/tujuan.json, WhatsApp dari config — tidak ditulis keras di repo.

    Telegram lebih dulu: percobaan ulang WhatsApp bisa memakan menit, dan batas waktu cron tidak
    boleh menghabiskan giliran satu-satunya kanal yang masih hidup.
    """
    tujuan = []
    try:
        ke = json.loads(TUJUAN_JSON.read_text(encoding="utf-8"))["telegram"]
        if not isinstance(ke, str) or not ke.strip():
            raise ValueError("ID harus teks tak kosong")
        tujuan.append(("telegram", ke.strip()))
    except Exception as e:  # noqa: BLE001
        print(f"(tujuan telegram dilewati: {type(e).__name__}: {str(e)[:100]})", file=sys.stderr)
    try:
        d = json.loads(OPENCLAW_JSON.read_text(encoding="utf-8"))
        tujuan.append(("whatsapp", d["channels"]["whatsapp"]["allowFrom"][0]))
    except Exception:  # noqa: BLE001
        print("(whatsapp tidak terbaca dari config OpenClaw, dilewati)", file=sys.stderr)
    return tujuan


def kirim(pesan, tujuan, kering=False):
    """Kirim ke tiap tujuan, dengan percobaan ulang.

    Sengaja tidak meminjam kirim() milik laporan-bulanan.py walau isinya mirip: penjaga harus
    bergantung pada sesedikit mungkin kode lain (ADR-0011), supaya skrip lain yang rusak tidak
    ikut membungkamnya.
    """
    hasil = []
    for kanal, ke in tujuan:
        argv = ["openclaw", "message", "send", "--channel", kanal, "--target", ke, "-m", pesan]
        if kering:
            argv.append("--dry-run")
        for i in range(1 if kering else KIRIM_COBA):
            if i:
                time.sleep(KIRIM_JEDA)
            kode, keluaran, galat = jalankan(argv, timeout=40)
            if kode == 0:
                break
            print(f"(percobaan {i + 1} ke {kanal} gagal: {(galat or keluaran).strip()[:120]})",
                  file=sys.stderr)
        hasil.append((kanal, ke, kode == 0, (galat or keluaran).strip()[:160]))
    return hasil


def susun(masalah):
    kritis = [m for m in masalah if m[0] == "KRITIS"]
    baris = [f"🚨 *Gateway bermasalah* — {len(kritis)} kritis, "
             f"{len(masalah) - len(kritis)} peringatan",
             f"_{datetime.now():%d %b %Y %H:%M}_", ""]
    for tingkat, judul, rinci in sorted(masalah, key=lambda m: m[0] != "KRITIS"):
        baris.append(f"{'🔴' if tingkat == 'KRITIS' else '🟡'} *{judul}*")
        if rinci:
            baris.append(f"   {rinci}")
        baris.append("")
    baris.append("_Dikirim penjaga kesehatan, tanpa model — lihat scripts/periksa-kesehatan.py_")
    return "\n".join(baris).strip()


def main():
    ap = argparse.ArgumentParser(description="Penjaga kesehatan gateway (tanpa model)")
    ap.add_argument("--kirim", action="store_true", help="kirim peringatan kalau ada masalah")
    ap.add_argument("--paksa", action="store_true", help="abaikan peredam ulangan")
    ap.add_argument("--uji-kirim", action="store_true",
                    help="kirim pesan uji (--dry-run) untuk membuktikan jalur kirim hidup")
    ap.add_argument("--ke", action="append", metavar="KANAL:TUJUAN",
                    help="tujuan peringatan, bisa diulang (mis. telegram:12345678)")
    a = ap.parse_args()

    tujuan = ([tuple(x.split(":", 1)) for x in a.ke] if a.ke else tujuan_baku())

    if a.uji_kirim:
        if not tujuan:
            print("Tidak ada tujuan. Pakai --ke kanal:tujuan"); return 2
        for kanal, ke, ok, ket in kirim("uji penjaga kesehatan", tujuan, kering=True):
            print(f"{'✅' if ok else '❌'} {kanal} -> {ke}: {ket or 'siap'}")
        return 0

    masalah = (periksa_cron() + periksa_oauth() + periksa_bills() + periksa_sheets()
                + periksa_akun() + periksa_whatsapp())

    if not masalah:
        print(f"✅ Sehat — {datetime.now():%d %b %H:%M}. Cron jalan, OAuth berlaku, buku kas hidup.")
        return 0

    laporan = susun(masalah)
    print(laporan)

    if not a.kirim:
        print("\n(tidak dikirim — tambahkan --kirim)")
        return 0

    s = sidik(masalah)
    if not boleh_kirim(s, a.paksa):
        print(f"\n(sudah dikabari <{REDAM_JAM} jam lalu dengan isi sama — tidak diulang)")
        return 0
    if not tujuan:
        print("\n❌ Tidak ada tujuan pengiriman."); return 2

    # WhatsApp yang mati tidak dicoba kalau ada kanal lain: pasti gagal, dan Gateway mengantrekan
    # pesannya lalu mengirimnya basi saat tersambung lagi (terjadi 20 Des 2026).
    if any(judul == JUDUL_WA_MATI for _, judul, _ in masalah):
        tujuan = [t for t in tujuan if t[0] != "whatsapp"] or tujuan

    ada_yang_sampai = False
    for kanal, ke, ok, ket in kirim(laporan, tujuan):
        print(f"\n{'✅ terkirim' if ok else '❌ GAGAL'} {kanal} -> {ke}" + (f": {ket}" if ket else ""))
        ada_yang_sampai = ada_yang_sampai or ok
    # Catat HANYA kalau sampai (satu kanal cukup: penerimanya orang yang sama). Dulu dicatat juga saat gagal, sehingga peredam menahan
    # peringatan yang tidak pernah diterima siapa pun selama 12 jam.
    if ada_yang_sampai:
        catat(s)
    return 0 if ada_yang_sampai else 1


if __name__ == "__main__":
    sys.exit(main())
