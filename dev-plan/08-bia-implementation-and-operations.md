# 08 — Implementasi BIA configuration dan operasional lokal

Status: **EXISTING**, 17 November 2026. Dokumen ini menjadi acuan terbaru untuk pekerjaan parameter dan template approval BIA, menggantikan asumsi awal bahwa modul BIA belum tersedia.

## Revisi BIA Configuration — 18 November 2026

Acuan tambahan: `../../docs/BIA_terisi.xlsx`, dibandingkan dengan template kosong, termasuk gambar matriks impact. Perubahan tetap pada konfigurasi BIA; SCCA digunakan sebagai referensi pola UI/versioning.

- Export personel: `GET /api/admin/bianca-config/versions/{id}/personnel.xlsx`, permission `bianca.config.view`. Mengambil **data tersimpan** versi yang dipilih, termasuk kategori nonaktif. Builder `app/services/bianca/config_export.py` memberi header, lebar kolom, wrap/tinggi baris, filter, freeze panes, dan print landscape. Label pengguna ditulis sebagai text Excel, bukan formula.
- `reference.py` melengkapi payload lama pada salinan, tanpa menulis ulang JSON published atau seed migration V1. Tidak ada perubahan schema database/migration.
- Lists kini mencakup `generic_values`, `downstream_capacity`, dan `expected_support_capacity`; kapasitas per fungsi/recovery tetap `percentages`. Support capacity adalah master referensi karena belum ada field assessment terpisah. Downstream memakai parameternya sendiri pada validasi, form dan template Excel aplikasi.
- Metadata list menampilkan `id`, `value`, `data_type`, di samping `code`, `label`, `text`, `active`. Value adalah kode yang tersimpan; pilihan durasi/persen/Yes-No tetap string. ID Yes/No = `1`/`0`; master lain mengikuti nomor baris workbook yang dinormalisasi, ID pilihan baru deterministik dan tidak bergantung urutan. Skor impact tetap integer 1–3. Request legacy tanpa metadata tetap diterima.
- `financial_bands` memuat lima deskripsi band loss; `impact_matrix` memuat definisi regulatory/customer score 1–3. Keduanya panduan, bukan aturan interval otomatis. Highlight tetap memakai `loss_alert_idr` dan `score_alert`.
- Expected MTD tetap 15 durasi dengan kategori. NA/SLA pada master Expected MTD tidak mempunyai kategori di Excel: ditampilkan sebagai referensi dan tidak diaktifkan sebagai Expected MTD assessment. Dependency MTD tetap dapat memakai NA/SLA.
- Panduan tambahan mencakup Expected MTD, IT/non-IT, alternate site, RA dan critical timings. Attestation lima pernyataan lengkap tersedia sebagai reference text dan dapat diterapkan eksplisit melalui editor. Draft baru mempertahankan attestation versi asal.
- Changes mengembalikan `previous_version`, `previous_value`, `current_version`, `current_value`; `before`/`after` dipertahankan untuk kompatibilitas. Perbandingan terhadap versi asal memakai normalisasi yang sama agar field tambahan default tidak menjadi diff palsu.
- Master aplikasi, lokasi dan group tetap pada sumber existing; data assessment contoh terisi tidak disalin menjadi parameter.

Verifikasi sesi ini: pemeriksaan schema nyata untuk seluruh 12 list (termasuk penolakan ID/value salah dan matrix/capacity invalid), kecocokan pilihan master terhadap workbook terisi, seed frozen, serta pembacaan ulang XLSX dengan openpyxl lulus. OpenAPI YAML berhasil diparse dan 1.246 internal reference terselesaikan. Regression API baru ditambahkan di `tests/bianca/test_config.py`. **Pytest/ruff backend penuh belum dijalankan**: Docker API ditolak lingkungan, dependency tidak tersedia dan instalasi terhalang DNS. Hasil baseline 17 November di bawah adalah catatan sesi sebelumnya.

### Koreksi Changes per field (18 November 2026)

`config_diff.py` membandingkan nilai hingga field yang berubah. Contoh: edit Recovery menghasilkan `path: [guides, recovery]` dengan nilai Recovery saja. Arrays memakai identitas `code` (personel, list metadata, sign-off, financial band), `value` (Expected MTD), atau `score` (impact matrix). Tambah/hapus item menampilkan snapshot item tersebut saja, edit field menampilkan field tersebut saja, dan reorder menampilkan posisi lama/baru pada `@order` tanpa menyalin isi item. Penambahan/penghapusan tidak membuat laporan reorder palsu untuk item yang hanya bergeser.

Response tetap memuat previous/current version/value serta alias before/after. `part` adalah kelompok utama; `path` membedakan baris di dalam kelompok; `change` menentukan added/removed/changed secara eksplisit, termasuk nilai sebelumnya null. Changes merupakan **selisih bersih terhadap versi asal**, bukan riwayat setiap kali Save.

Penggantian attestation otomatis saat start draft telah dihapus. Draft baru mempertahankan teks versi asal; mengganti dengan workbook text menjadi aksi editor yang eksplisit. Nilai attestation yang sudah berubah pada draft lama tidak disembunyikan atau ditimpa: tetap muncul sebagai perubahan tersendiri.

Regression mencakup semua 12 list, guides, personnel, Expected MTD, matriks, signers, tambah/hapus/reorder, null/false/zero, serta edit yang dikembalikan ke nilai asal. Pemeriksaan pure diff dapat dijalankan tanpa database; test API recovery-only dan start-draft invariance ada pada `tests/bianca/test_config.py`.

Verifikasi koreksi: **12 test pure diff lulus**, 11 skenario UI berbasis API mock lulus, frontend typecheck/ESLint/build lulus, Python compilation dan OpenAPI parse/reference checks lulus. Test API/database penuh belum dijalankan karena keterbatasan dependency/Docker yang dicatat di atas.

## Cakupan dan struktur

Modul assessment rekan memakai namespace `bianca`. Fitur baru berada pada:

- `app/models/bianca/config.py`: `BiancaConfigVersion`, payload JSON bertipe, revision dan singleton slot draft/active.
- `app/schemas/bianca/config.py`: validasi kategori/rentang U, pilihan, durasi, batas workbook dan empat sign-off roles.
- `app/services/bianca/config.py`: seed, loading versi, validasi content, diff, pengajuan dan publikasi.
- `app/api/bianca/config.py`: administrasi `/api/admin/bianca-config/versions`.
- `app/services/bianca/defaults.py`: default runtime; snapshot seed migration dibekukan pada `migrations/data/bianca_config_v1.json`.
- Assessment existing ditambah `config_version_id`, `personnel_counts`, `personnel_notes`, dan `signoff_users`.

Lima kolom staff lama dipertahankan untuk kompatibilitas. Data dinamis memakai stable grade code; tidak perlu kolom baru untuk setiap kategori. Default Executive–Manager adalah U6–U9, sesuai Excel. Rentang U di sini kategori personel, terpisah dari organization level D-1/D-2 pada HR.

## Menu lokal: penyebab dan perbaikan

Frontend lokal memakai backend port 8001, database development port 3308. Sebelum perbaikan, database belum memiliki tabel/permission/menu BIANCA meskipun source sudah di-pull. Ditemukan dua migration heads: `f2a9c6b3d8e1` dan `e2c8b4f1a7d3`.

- Merge revision `a3b7c9d1e5f2` menyatukan keduanya.
- Revision `b7d2e8f4a6c1` menambahkan konfigurasi, seed V1, dan backfill personel existing.
- Migration dijalankan pada database lokal setelah backup.
- Menu berasal dari `/api/me/menu` dan DB, bukan otomatis dari folder `pages`.
- BIANCA > Manage tersedia. Menu Monitoring/Approval yang sebelumnya menunjuk halaman belum dibuat dinonaktifkan; template approval dikelola di Administration > BIA configuration.
- Refresh browser setelah backend/menu sync. Login ulang bila session/permission browser masih lama.

Backup sesi ini: `C:\Users\ASUS\AppData\Local\Temp\opencode\bcm-local-before-bia-config-20261117-110846.sql`. Backup berada di luar repository.

## Versioning dan publication

Satu active dan paling banyak satu draft; payload published tidak diedit. Draft dimulai dari active. Save memakai revision; revision lama menghasilkan 409. Perubahan setelah request menarik permintaan publikasi. Publikasi harus dilakukan orang berbeda dari pengaju.

Permission baru: `bianca.config.view`, `bianca.config.manage`, `bianca.config.publish`. Administrator mendapatkannya melalui sync existing. Grant ke role organisasi lain belum diputuskan dan tidak otomatis diperluas. Admin dapat mengaturnya di Roles and permissions.

Assessment dipin pada config version. Lookup dan calculate menerima `assessment_id` agar memakai versi record dan memeriksa akses. Form baru mengirim `config_version_id` sebagai pemeriksaan perubahan versi sebelum save; server tetap memilih active configuration.

## Parameter dan batas semantik

Pengelola dapat mengatur kategori/U levels/keaktifan/urutan/note requirement, horizon, pilihan MTD, pemetaan kategori, capacity, strategi, frekuensi, threshold, highlight score, konversi hari/minggu, guide dan sign-off template.

- U bounds wajib berpasangan, awal ≤ akhir, rentang kategori aktif tidak overlap.
- Published grade codes tidak dihapus; nonaktifkan. Ini menjaga provenance dan data lama.
- Yes/No, tiga code dependency dan tiga kategori fungsi adalah semantic codes aplikasi. Angka skor tetap dalam skala 1–3.
- Batas fungsi 1–30, dependency 1–4 dan periode 1–24 divalidasi; konfigurasi tidak menerima formula executable.
- Suggested MTD tetap input assessor mengikuti guide; threshold digunakan untuk alert. Auto-selection Suggested MTD belum menjadi fitur.
- Vital record/location wajib untuk Business Critical, mengikuti heading workbook.
- Review guide teks saat threshold diubah; deskripsi guide tidak otomatis ditulis ulang dari angka.

### Mengambil data Lists

- GET /api/admin/bianca-config/versions/{id} mengembalikan semua baris per list pada `list_items`, termasuk baris nonaktif. GET daftar versi menyediakan field yang sama pada setiap versi.
- GET /api/bianca/lookups mengembalikan baris aktif dari versi published yang digunakan. Gunakan `assessment_id` pada query untuk mengikuti versi asesmen yang sudah tersimpan.
- Setiap baris memiliki code, label, text (opsional), dan active. Urutan berasal dari posisi baris dalam array. Code tetap menjadi nilai yang dipakai validasi BIA dan Excel.

Versi lama otomatis mendapat baris awal dengan Label sama seperti Code. Penyimpanan draft memakai `revision` dan tetap mempertahankan array kode untuk pemakai API yang sudah ada.

## Approval template versus assessment approval

Empat kode tetap: `bcm_coordinator`, `group_head`, `head_of`, `bcm_head`. Coordinator creator/submission; tiga role berikut dapat diurutkan dan memakai chosen/default/fixed signer. Signer wajib aktif dan memiliki `bianca.access`.

Form BIA mempunyai tab Approval template. Submit memeriksa assignment, lalu membuat snapshot user/name/designation dan pending role sesuai template. Optional unassigned step tidak menjadi pending step. Signer yang ditugaskan dapat membaca record lintas Group.

**Batas release:** approval publikasi konfigurasi sudah berjalan. Inbox dan aksi approve/reject assessment BIA belum diimplementasikan; submit hanya mencatat penanda tangan dan mengunci draft. UI menjelaskan batas ini. Pelaksanaan workflow assessment tetap pekerjaan terkoordinasi berikutnya.

## Excel

Builder menghasilkan format BIANCA **1.1** dengan metadata config version ID/code. Layout dihitung per request, bukan mengubah global constants; periode, kategori personel dan jumlah slot mengikuti versi. Import mendukung legacy format **1.0** memakai baseline V1 serta format 1.1 memakai versi published yang dicatat di file.

Mengganti draft dari workbook versi konfigurasi berbeda ditolak dengan conflict; preview memakai draft yang sama agar konsisten. Link template dari draft menyertakan `assessment_id`. Template yang dibangun aplikasi berbeda layout dari Excel referensi asli; import langsung workbook referensi asli belum dijanjikan.

## Database, seed dan demo

Jalankan dari root backend pada environment development yang benar:

```powershell
# Membuat/memperbarui schema, sync RBAC dan bootstrap sesuai konfigurasi existing
docker compose exec -T backend python -m app.migrate

# Seed konfigurasi awal BIA jika belum ada; tidak menimpa konfigurasi aktif
docker compose exec -T backend flask bianca seed-config

# Satu demo draft untuk akun existing yang memiliki Group dan bianca.create
docker compose exec -T backend flask bianca seed-demo --owner "email-akun-anda"

# Memeriksa migrasi
docker compose exec -T backend flask db heads
docker compose exec -T backend flask db check
```

Seed konfigurasi berbeda dari seed assessment. Demo dibuat incomplete agar pengguna dapat memeriksa parameter/required fields; tidak submit, tidak mengirim email, tidak mengubah profil/hak user, idempotent per owner, dan ditolak pada production.

## Verifikasi baseline (17 November 2026)

- Regression BIA/auth/admin/docs/CLI: **155 passed, 1 skipped** pada pemeriksaan terakhir.
- `flask db check`: tidak ada perbedaan model/migration.
- Fresh MySQL: seluruh migration berhasil dari database kosong pada schema sementara; schema dibersihkan setelah pemeriksaan.
- Frontend: typecheck, build dan empat Playwright UI tests BIA configuration lulus.
- Test backend mencakup invalid U ranges, permission/CSRF, stale revision, four-eyes publish, old/new version isolation, dynamic workbook/personnel dan BIA-only signer picker.

Container development memiliki environment override untuk sealing/docs. Untuk test yang mengharapkan default local, gunakan proses terisolasi berikut; ini tidak mengubah konfigurasi aplikasi berjalan:

```powershell
docker compose exec -T backend env -u API_DOCS_ENABLED SEAL_SECRETS=optional pytest -q tests/bianca tests/test_docs.py tests/auth/test_auth.py tests/admin/test_admin.py tests/test_cli_guards.py
```

## Graphify

Belum diperlukan untuk task ini: source BIA sudah terpetakan dan dev-plan menyediakan navigasi. Tidak ada instalasi atau graph extraction yang dijalankan. Evaluasi ulang jika penelusuran lintas modul menjadi rutin; scope source harus mengecualikan dependency/generated files dan data operasional.
