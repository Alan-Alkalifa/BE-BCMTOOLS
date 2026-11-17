# Development context — Backend BCM Tools

**Acuan terbaru:** [08 — Implementasi BIA dan operasional](08-bia-implementation-and-operations.md). Cakupan tugas kini khusus parameter dan template approval BIA. Modul rekan sudah tersedia sebagai `bianca`; dokumen awal di bawah merekam discovery sebelum pull tersebut.

Dokumentasi kerja untuk melanjutkan pengembangan BCM Tools, berdasarkan penelusuran kode dan template BIA pada **17 November 2026**. Bahasa dokumentasi Indonesia; bahasa UI existing Inggris.

## Mulai dari sini

| Dokumen | Kegunaan |
|---|---|
| [01 — Sistem saat ini](01-current-system.md) | Arsitektur, modul, pemilik data, dan titik masuk kode |
| [02 — Analisis Excel BIA](02-bia-workbook-analysis.md) | Sheet, field, formula, gambar panduan, dan anomali template |
| [03 — Domain dan desain data](03-bia-domain-and-data-design.md) | Istilah, kandidat aturan, relasi, dan keputusan pemodelan |
| [04 — API, workflow, integrasi](04-api-workflow-and-integrations.md) | Kontrak usulan dan dampak pada modul existing |
| [05 — Roadmap](05-development-roadmap.md) | Urutan kerja, dependency, dan acceptance criteria |
| [06 — Keputusan dan pertanyaan](06-decisions-and-open-questions.md) | Jawaban pengguna dan register klarifikasi lintas project |
| [07 — Panduan development](07-development-guide.md) | Cara melanjutkan pekerjaan dan memilih verifikasi |
| [08 — Implementasi BIA dan operasional](08-bia-implementation-and-operations.md) | Source aktual, migration/menu fix, seed, versioning dan batas release |

Dokumentasi frontend: [FE dev-plan](../../FE-BCMTOOLS/dev-plan/README.md).

## Cara membaca status informasi

- **EXISTING**: terlihat pada source code; bukan jaminan sudah diverifikasi di deployment.
- **EXCEL**: terbaca pada workbook acuan, termasuk komentar dan gambar panduan.
- **CONFIRMED**: dinyatakan pengguna dalam sesi discovery ini.
- **PROPOSED**: saran desain; belum menjadi kesepakatan atau implementasi.
- **OPEN**: keputusan yang masih memerlukan jawaban pemilik proses.

Jika kode, dokumen, dan kebutuhan baru berbeda, telusuri buktinya dan perbarui dokumen. Jangan menganggap endpoint, tabel, permission, atau layar berlabel PROPOSED sudah tersedia.

## Baseline

- Backend: `D:\.MAGANGHUB\.CIMB\BE-BCMTOOLS`, commit `e26da64` saat penelusuran.
- Frontend: `D:\.MAGANGHUB\.CIMB\FE-BCMTOOLS`, commit `f790380` saat penelusuran.
- Workbook: `D:\.MAGANGHUB\.CIMB\docs\Template_BIA_Ver2.4 (5).xlsx`.
- SHA-256 workbook: `78e796e677bb00849ff07f3d1f543c7ce935a3a4f63adb3f582f1631be83e20d`.
- Penelitian ini berbasis source, konfigurasi non-secret, test source, dan inspeksi OOXML workbook. Aplikasi dan test suite tidak dijalankan untuk menyatakan kondisi runtime.

## Konteks yang harus dibawa ke sesi berikutnya

1. Cakupan terbaru: **pengelolaan parameter dan template approval BIA**.
2. Prioritas yang diminta: aturan bisnis/approval, integrasi antarmodul, import/export Excel, serta alur/tampilan. Urutan antarempatnya belum diperingkat.
3. File Excel yang diberikan adalah **acuan resmi untuk pekerjaan ini**, meskipun label versinya tidak konsisten.
4. Satu dokumen BIA mewakili Group/Sub Direktorat/Business Function: **belum diputuskan**.
5. Approval memakai **empat peran pada Excel** sebagai dasar. Urutan digital, kewenangan, dan rejection belum dirinci.
6. Sumber aplikasi/RTO/RPO untuk BIA dan hubungan dengan BIANCA: **belum diputuskan/belum diketahui**.
7. Setelah pull, BIA tersedia dengan namespace `bianca`; konfigurasi versioned dan personel dinamis sudah ditambahkan. Baca dokumen 08.

## Pemeliharaan

Sesudah keputusan bisnis: update `06` lalu spesifikasi yang terdampak di kedua repository. Sesudah implementasi: ubah status menjadi EXISTING hanya dengan menyertakan path implementasi dan hasil verifikasinya. Simpan backlog yang selesai beserta tanggal; jangan hilangkan alasan keputusan.

Verifikasi dokumentasi awal: 15 file Markdown lintas FE/BE, 42 tautan lokal valid, heading/code fence/UTF-8 dan register Q01–Q64 diperiksa. File dev-plan awal kini sudah ada dalam history pull; perhatikan aturan ignore untuk dokumen baru bila hendak memasukkannya ke version control.
