# Akun wajib diisi sejak cutover, ditegakkan `catat.py`

> **Menutup** bagian yang ditunda [0028](0028-akun-baku-cutover-hari-pengecekan.md) ("Mewajibkan
> `akun` terisi sejak cutover"). Nomor 0034 dipakai PR yang belum digabung.

Fitur Akun aktif 10 Nov 2026, tetapi kewajiban mengisinya tidak pernah dipasang: `catat.py` menerima
Akun kosong tanpa berkata apa-apa. Sampai 27 Nov bot tetap bertanya; sejak 29 Nov tidak satu pun dari
sekitar 100 Pratinjau memuat Akun, padahal model, konfigurasi, dan AGENTS.md sama. Pada 27 Des, 148
baris sejak cutover tidak ber-Akun. Akun yang sudah dijawab pengguna pun kadang tidak ikut disimpan.

## Keputusan

- **`catat.py` menolak Akun kosong** untuk tanggal sejak cutover selama fitur aktif, dengan daftar
  pilihan, juga saat `--uji`: bot terpaksa bertanya sebelum Pratinjau. Dicek sesudah duplikat, supaya
  transaksi yang sudah tercatat tidak ditanya Akunnya.
- **Keluaran `OK` memuat `akun`**, disalin ke Pratinjau seperti kolom lain.
- **Baris baru dari Google Sheets dikecualikan.** Baris yang ditolak hilang dari Sheet pada penulisan
  ulang; kehilangan catatan lebih buruk daripada Akun yang masih bisa dilengkapi. `akun.py` tetap
  menghitung baris tanpa Akun.

## Ditolak

- **Hanya memperketat AGENTS.md.** Aturannya sudah ada dan berhenti diikuti (pelajaran ADR-0028).
- **Akun bawaan per Pembeli.** Satu orang membayar dari beberapa Akun, dan pembayar sering bukan
  Pembelinya; hasilnya tebakan yang tampak seperti fakta.
- **Mengubah `buku.py`.** Baris lama tanpa Akun harus tetap bisa dikoreksi di kolom lain.
