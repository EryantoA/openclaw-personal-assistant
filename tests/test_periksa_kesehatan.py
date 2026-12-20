"""Tes sinyal Sheets, Akun, WhatsApp, dan pengiriman di scripts/periksa-kesehatan.py — tanpa model (ADR-0011).

    python3 -m unittest tests/test_periksa_kesehatan.py
"""
import importlib.util
import json
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

AKAR = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("kesehatan", AKAR / "scripts" / "periksa-kesehatan.py")
pk = importlib.util.module_from_spec(spec)
spec.loader.exec_module(pk)

SEKARANG = datetime(2026, 11, 1, 18, 0, 0)


def iso(menit_lalu):
    return (SEKARANG - timedelta(minutes=menit_lalu)).isoformat(timespec="seconds")


class SinyalSheets(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        d = Path(self._tmp.name)
        self.config, self.status = d / "sheets.json", d / "sheets-status.json"
        for nama, nilai in (("CONFIG_SHEETS", self.config), ("STATUS_SHEETS", self.status)):
            p = mock.patch.object(pk, nama, nilai)
            p.start()
            self.addCleanup(p.stop)
        self.config.write_text("{}")

    def tulis_status(self, **isi):
        dasar = {"waktu": iso(5), "hasil": "sukses", "pesan": "", "waktu_sukses": iso(5)}
        self.status.write_text(json.dumps({**dasar, **isi}))

    def periksa(self):
        return pk.periksa_sheets(sekarang=SEKARANG)

    def test_sinkron_yang_belum_dikonfigurasi_bukan_masalah(self):
        self.config.unlink()

        self.assertEqual(self.periksa(), [])

    def test_sinkron_yang_baru_sukses_sehat(self):
        self.tulis_status()

        self.assertEqual(self.periksa(), [])

    def test_gagal_sesaat_sementara_sukses_terakhir_masih_baru_tidak_mengusik(self):
        self.tulis_status(hasil="gagal", pesan="ConnectionError: putus", waktu=iso(2), waktu_sukses=iso(17))

        self.assertEqual(self.periksa(), [])

    def test_sukses_terakhir_lewat_ambang_diperingatkan_dengan_sebab_percobaan_terakhir(self):
        self.tulis_status(hasil="gagal", pesan="HTTP 403: ditolak", waktu=iso(3),
                          waktu_sukses=iso(60 * pk.SHEETS_MANDEK_JAM + 30))

        (tingkat, judul, rinci), = self.periksa()

        self.assertEqual(tingkat, "PERINGATAN")
        self.assertIn("Sheets", judul)
        self.assertIn("HTTP 403", rinci)
        self.assertIn("gagal", rinci)

    def test_ditolak_yang_butuh_manusia_menyebut_pesannya(self):
        self.tulis_status(hasil="ditolak", pesan="Header worksheet 'Buku Kas' berubah",
                          waktu_sukses=iso(60 * pk.SHEETS_MANDEK_JAM + 1))

        (_, _, rinci), = self.periksa()

        self.assertIn("Header worksheet", rinci)

    def test_belum_pernah_sukses_sama_sekali_diperingatkan(self):
        self.tulis_status(hasil="gagal", pesan="google-auth belum terpasang", waktu_sukses=None)

        (_, _, rinci), = self.periksa()

        self.assertIn("google-auth", rinci)
        self.assertIn("belum pernah", rinci)

    def test_dikonfigurasi_tetapi_tidak_pernah_jalan_diperingatkan(self):
        (tingkat, judul, rinci), = self.periksa()

        self.assertEqual(tingkat, "PERINGATAN")
        self.assertIn("belum pernah", rinci)

    def test_berkas_status_rusak_diperingatkan_bukan_dianggap_sehat(self):
        self.status.write_text("{")

        (tingkat, _, rinci), = self.periksa()

        self.assertEqual(tingkat, "PERINGATAN")
        self.assertIn("tidak terbaca", rinci)

    def test_sinyal_tidak_memanggil_model_atau_proses_luar(self):
        self.tulis_status()
        with mock.patch.object(pk, "jalankan", side_effect=AssertionError("tidak boleh memanggil proses")):
            self.assertEqual(self.periksa(), [])

    def test_status_yang_bentuknya_salah_diperingatkan_bukan_menjatuhkan_penjaga(self):
        for isi in ("[]", "null", "123", '{"waktu_sukses": 123}', '{"waktu_sukses": ["x"]}',
                    '{"waktu_sukses": "2026-11-01T17:00:00+07:00"}', '{"waktu_sukses": "bukan tanggal"}'):
            with self.subTest(isi=isi):
                self.status.write_text(isi)

                hasil = self.periksa()  # tidak boleh melempar

                self.assertEqual(len(hasil), 1)
                self.assertEqual(hasil[0][0], "PERINGATAN")

    def test_waktu_sukses_di_masa_depan_diperingatkan_jam_sistem_dicurigai(self):
        self.tulis_status(waktu_sukses=iso(-120))

        (tingkat, _, rinci), = self.periksa()

        self.assertEqual(tingkat, "PERINGATAN")
        self.assertIn("masa depan", rinci)

    def test_sukses_basi_tanpa_percobaan_baru_menjelaskan_kemungkinan_sebabnya(self):
        self.tulis_status(hasil="sukses", waktu=iso(60 * 5), waktu_sukses=iso(60 * 5))

        (_, _, rinci), = self.periksa()

        self.assertNotIn("percobaan terakhir sukses", rinci)
        self.assertIn("tidak ada sinkron baru", rinci)
        self.assertIn("Mac", rinci)  # baru bangun dari tidur: sinkron menyusul


BILLS_HEADER = "tanggal,tipe,kategori,jumlah,akun\n"


class SinyalAkun(unittest.TestCase):
    """Konsistensi Akun (ADR-0028): Saldo Bersama sebelum cutover bisa bergeser diam-diam saat
    transaksi lama dihapus/diubah (10 Nov 2026). Penjaga memakai akun.periksa()."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        d = Path(self._tmp.name)
        self.bills, self.akun = d / "bills.csv", d / "akun.json"
        for nama, nilai in (("BILLS", self.bills), ("AKUN", self.akun)):
            p = mock.patch.object(pk, nama, nilai)
            p.start()
            self.addCleanup(p.stop)
        self.bills.write_text(
            BILLS_HEADER
            + "2026-10-01,pemasukan,opening_balance,1000000,\n"
            + "2026-10-20,pengeluaran,food,300000,\n"
            + "2026-11-09,pengeluaran,food,50000,Tunai Ayah\n",  # sesudah cutover: tak dihitung
            encoding="utf-8")

    def tulis_akun(self, global_=700000, awal=(400000, 300000)):
        self.akun.write_text(json.dumps({
            "cutover": "2026-11-09",
            "saldo_global_saat_cutover": global_,
            "akun": [{"id": f"a{i}", "nama": f"Akun {i}", "saldo_awal": s} for i, s in enumerate(awal)],
        }), encoding="utf-8")

    def test_konsisten_diam(self):
        self.tulis_akun()

        self.assertEqual(pk.periksa_akun(), [])

    def test_akun_json_tidak_ada_diam(self):
        self.assertEqual(pk.periksa_akun(), [])

    def test_fitur_akun_belum_aktif_diam(self):
        self.tulis_akun(awal=(400000, None))

        self.assertEqual(pk.periksa_akun(), [])

    def test_transaksi_lama_dihapus_diperingatkan_dengan_selisih_dan_perintah_cek(self):
        self.tulis_akun()
        self.bills.write_text(BILLS_HEADER + "2026-10-01,pemasukan,opening_balance,1000000,\n",
                              encoding="utf-8")  # pengeluaran 300.000 sebelum cutover hilang

        (tingkat, judul, rinci), = pk.periksa_akun()

        self.assertEqual(tingkat, "PERINGATAN")
        self.assertIn("Akun", judul)
        self.assertIn("300.000", rinci)
        self.assertIn("python3 scripts/akun.py --cek", rinci)

    def test_jumlah_saldo_awal_tidak_sama_diperingatkan(self):
        self.tulis_akun(awal=(400000, 250000))

        (tingkat, _, rinci), = pk.periksa_akun()

        self.assertEqual(tingkat, "PERINGATAN")
        self.assertIn("50.000", rinci)

    def test_data_rusak_diperingatkan_bukan_menjatuhkan_penjaga(self):
        kasus = {
            "akun.json bukan JSON": lambda: self.akun.write_text("{"),
            "akun.json bukan objek": lambda: self.akun.write_text("[]"),
            "akun tanpa daftar": lambda: self.akun.write_text('{"cutover": "2026-11-09"}'),
            "cutover bukan tanggal": lambda: self.akun.write_text(json.dumps(
                {"cutover": "kemarin", "saldo_global_saat_cutover": 1, "akun": [{"nama": "A", "saldo_awal": 1}]})),
            "bills.csv tanpa kolom wajib": lambda: (self.tulis_akun(), self.bills.write_text("x,y\n1,2\n")),
        }
        for nama, rusak in kasus.items():
            with self.subTest(nama):
                rusak()

                hasil = pk.periksa_akun()  # tidak boleh melempar

                self.assertEqual(len(hasil), 1)
                self.assertEqual(hasil[0][0], "PERINGATAN")
                self.assertIn("akun.py --cek", hasil[0][2])

    def test_akun_py_yang_gagal_diimpor_diperingatkan_bukan_menjatuhkan_penjaga(self):
        self.tulis_akun()
        with mock.patch.dict("sys.modules", {"akun": None}):  # import akun -> ImportError

            (tingkat, judul, _), = pk.periksa_akun()

        self.assertEqual(tingkat, "PERINGATAN")
        self.assertIn("tidak bisa jalan", judul)

    def test_sinyal_tidak_memanggil_model_atau_proses_luar(self):
        self.tulis_akun()
        with mock.patch.object(pk, "jalankan", side_effect=AssertionError("tidak boleh memanggil proses")):
            self.assertEqual(pk.periksa_akun(), [])


class SinyalWhatsApp(unittest.TestCase):
    """Logout 17 Des 2026 tak terlapor 3 hari: status kanal tidak pernah diperiksa."""

    def setUp(self):
        p = mock.patch.object(pk.time, "sleep")
        self.tidur = p.start()
        self.addCleanup(p.stop)

    def periksa(self, *status):
        jawab = [(0, json.dumps({"channels": {"whatsapp": s} if s else {}}), "") for s in status]
        with mock.patch.object(pk, "jalankan", side_effect=jawab):
            return pk.periksa_whatsapp()

    SEHAT = {"configured": True, "linked": True, "connected": True, "healthState": "healthy"}
    PUTUS = {**SEHAT, "connected": False, "healthState": "stopped", "lastError": "Connection Failure"}

    def test_tersambung_diam(self):
        self.assertEqual(self.periksa(self.SEHAT), [])

    def test_kanal_tidak_dipakai_diam(self):
        self.assertEqual(self.periksa(None), [])
        self.assertEqual(self.periksa({**self.PUTUS, "enabled": False}), [])

    def test_logout_kritis_dengan_perintah_tautkan_ulang_tanpa_menunggu(self):
        for status in ({**self.PUTUS, "healthState": "logged-out"}, {**self.PUTUS, "linked": False}):
            with self.subTest(status=status):
                [(tingkat, judul, rinci)] = self.periksa(status)
                self.assertEqual((tingkat, judul), ("KRITIS", pk.JUDUL_WA_MATI))
                self.assertIn("openclaw channels login --channel whatsapp", rinci)
        self.tidur.assert_not_called()

    def test_putus_sesaat_yang_pulih_tidak_mengusik(self):
        self.assertEqual(self.periksa(self.PUTUS, self.SEHAT), [])

    def test_putus_yang_menetap_kritis_dengan_sebabnya(self):
        [(tingkat, judul, rinci)] = self.periksa(self.PUTUS, self.PUTUS)

        self.assertEqual((tingkat, judul), ("KRITIS", pk.JUDUL_WA_MATI))
        self.assertIn("Connection Failure", rinci)

    def test_status_tak_terbaca_diperingatkan_bukan_dianggap_sehat(self):
        for jawab in ((1, "", "gateway mati"), (0, "bukan json", ""), (0, "[]", "")):
            with self.subTest(jawab=jawab), mock.patch.object(pk, "jalankan", return_value=jawab):
                [(tingkat, _, _)] = pk.periksa_whatsapp()
                self.assertEqual(tingkat, "PERINGATAN")


class TujuanPeringatan(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        d = Path(self._tmp.name)
        self.config, self.tujuan = d / "openclaw.json", d / "tujuan.json"
        self.config.write_text(json.dumps({"channels": {"whatsapp": {"allowFrom": ["+62000"]}}}))
        for nama, nilai in (("OPENCLAW_JSON", self.config), ("TUJUAN_JSON", self.tujuan)):
            p = mock.patch.object(pk, nama, nilai)
            p.start()
            self.addCleanup(p.stop)

    def test_telegram_didahulukan_supaya_whatsapp_yang_macet_tidak_menahannya(self):
        self.tujuan.write_text('{"telegram": "123", "discord": "456"}')

        self.assertEqual(pk.tujuan_baku(), [("telegram", "123"), ("whatsapp", "+62000")])

    def test_tujuan_json_tidak_ada_atau_rusak_tetap_ke_whatsapp(self):
        self.assertEqual(pk.tujuan_baku(), [("whatsapp", "+62000")])
        for isi in ("{rusak", "[]", '{"telegram": ""}', '{"telegram": 5}'):
            with self.subTest(isi=isi):
                self.tujuan.write_text(isi)
                self.assertEqual(pk.tujuan_baku(), [("whatsapp", "+62000")])

    def test_config_openclaw_tak_terbaca_tetap_ke_telegram(self):
        self.config.unlink()
        self.tujuan.write_text('{"telegram": "123"}')

        self.assertEqual(pk.tujuan_baku(), [("telegram", "123")])


class Pengiriman(unittest.TestCase):
    """main() --kirim dengan semua pemeriksaan dan pengirim dipalsukan."""

    WA, TG = ("whatsapp", "+62000"), ("telegram", "123")
    WA_MATI = ("KRITIS", "WhatsApp bot TERPUTUS", "logout")
    LAIN = ("KRITIS", "Cron 'x' GAGAL", "")

    def jalankan_main(self, masalah, tujuan, gagal=()):
        terkirim = []

        def kirim(pesan, ke, kering=False):
            terkirim.extend(k for k, _ in ke)
            return [(k, t, k not in gagal, "") for k, t in ke]

        ganti = {f"periksa_{n}": mock.Mock(return_value=[]) for n in
                 ("cron", "oauth", "bills", "sheets", "akun")}
        ganti.update(periksa_whatsapp=mock.Mock(return_value=masalah), kirim=kirim,
                     tujuan_baku=lambda: tujuan, boleh_kirim=lambda s, paksa: True, catat=mock.Mock())
        with mock.patch.multiple(pk, **ganti), mock.patch("sys.argv", ["x", "--kirim"]), \
                mock.patch("builtins.print"):
            kode = pk.main()
            return kode, terkirim, pk.catat.called

    def test_whatsapp_mati_hanya_dikirim_ke_telegram(self):
        self.assertEqual(self.jalankan_main([self.WA_MATI], [self.TG, self.WA]), (0, ["telegram"], True))

    def test_whatsapp_mati_tanpa_tujuan_lain_tetap_dicoba(self):
        self.assertEqual(self.jalankan_main([self.WA_MATI], [self.WA], gagal=("whatsapp",)),
                         (1, ["whatsapp"], False))

    def test_masalah_lain_dikirim_ke_keduanya(self):
        self.assertEqual(self.jalankan_main([self.LAIN], [self.TG, self.WA]),
                         (0, ["telegram", "whatsapp"], True))

    def test_sampai_di_satu_kanal_sudah_dianggap_dikabari(self):
        self.assertEqual(self.jalankan_main([self.LAIN], [self.TG, self.WA], gagal=("telegram",))[::2],
                         (0, True))

    def test_gagal_di_semua_kanal_tidak_dicatat(self):
        self.assertEqual(self.jalankan_main([self.LAIN], [self.TG, self.WA],
                                            gagal=("telegram", "whatsapp"))[::2], (1, False))


if __name__ == "__main__":
    unittest.main()
