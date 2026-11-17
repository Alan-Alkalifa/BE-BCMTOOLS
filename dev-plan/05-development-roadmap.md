# 05 — Roadmap backend dan acceptance criteria

Status: **PROPOSED**. Ini dependency order teknis, bukan komitmen timeline atau ranking bisnis. Pengguna meminta BIA sekaligus peningkatan aturan/approval, integrasi, Excel, serta UX.

## Tahap 0 — Tutup keputusan berdampak besar

Output: keputusan unit assessment, ownership organisasi, proses empat peran, policy MTD/durasi/boundary, sumber master, period/renewal, dan target import/export. Gunakan [06](06-decisions-and-open-questions.md).

Selesai jika terdapat contoh BIA terisi yang sudah disetujui, satu end-to-end walkthrough, dan expected outcome kasus batas. Desain exploratory boleh berlangsung sambil menunggu; constraint DB final tidak didasarkan pada asumsi unit assessment.

## Tahap 1 — Fondasi dan vertical slice

1. Tambah domain BIA pada models/schemas/services/API dan registrasi.
2. Migration dan policy seed minimal; pisahkan template ID/hash dengan rule version.
3. Permission/menu/default grant yang disetujui dan record-level scope.
4. Create draft → satu fungsi → delapan impact points → save/load → preview perhitungan.
5. OpenAPI + type contract FE dan fixtures.

Acceptance: pengguna tanpa akses ditolak; creator/owner tersimpan server-side; money nol tetap nol; save draft boleh belum lengkap; compute memuat trigger horizon; selected policy version konsisten antara preview dan persisted result.

## Tahap 2 — Bagian BIA lengkap dan validasi

- Personnel, org chart, lokasi, Expected MTD/kategori, IT/non-IT dependency, recovery resources/vital records, critical timing.
- Stable function/child IDs dan ordering; operasi rename/reorder/delete terdefinisi.
- Readiness terstruktur; full recalculation saat save/submit; optimistic concurrency sesuai kontrak.

Acceptance: field lintas section mengacu fungsi sama; child ID dari assessment lain ditolak; NA/SLA tidak menjadi nol; RTO range diberi perlakuan resmi; hitung DAAT tersedia atau alasan unavailable; vital records conditional dan gap rules konsisten dengan UI.

## Tahap 3 — Empat peran, audit, dan tugas

- Assignment, submit/reject/approve/resubmit sesuai hasil keputusan.
- Snapshot signer/organization, immutable event history, transaction consistency.
- SMTP/outbox, reminder dan escalation jika disetujui.
- Integrasi tasks/Home dan audit domain BIA.

Acceptance: hanya signer yang berhak dapat memutuskan; concurrent decision tidak melompati step; rejection menyimpan alasan/history; role yang sama/signer inactive ditangani sesuai policy; email failure tidak menghapus keputusan; task counts tidak menduplikasi assessment.

## Tahap 4 — Excel, PDF, dan migrasi manual

- Spike kemampuan helper report untuk BIA sebelum menjanjikan template fidelity.
- Import preview/review/commit, warning sheet/cell dan provenance.
- Final report dengan fungsi lengkap, source snapshot, sign-off dan guide yang diperlukan.
- Kebijakan koreksi XLS-01–XLS-12 dan overflow disetujui.

Acceptance: fungsi 11–30 tidak hilang; fungsi 25 independen dari fungsi 26; output bisa dibuka dan diverifikasi BCM; supported round-trip tidak mengubah meaning; legacy signature tidak dipalsukan sebagai approval digital; unsupported template ditolak dengan pesan jelas.

## Tahap 5 — Monitoring, renewal, dan hardening relevan

- Monitoring organisasi/fungsi, approval bottleneck, expiry dan renewal sesuai policy.
- Bulk generation jika diperlukan; reporting aggregation yang tidak mencampur kategori fungsi dan aplikasi.
- Review query/index/pagination dengan volume representatif.
- UAT dua/lebih pengguna, role matrix, file valid/invalid, retry dan conflict.

Acceptance: list dan export mematuhi scope sama; historical BIA tidak berubah saat master update; renewal tidak membuat duplicate-open assessment; audit/report dapat ditelusuri ke policy/template/source.

## Track perbaikan modul existing

Kandidat berikut perlu skenario nyata dan prioritas pengguna; belum dinyatakan defect terkonfirmasi.

| ID | Kandidat | Langkah discovery | Bukti selesai |
|---|---|---|---|
| IMP-01 | Konsistensi aturan bisnis/approval | Buat role+state matrix per SCCA/RA/Location; pilih alur yang dirasa bermasalah | Expected transitions dan regression case yang disepakati |
| IMP-02 | Integrasi master lintas modul | Tetapkan owner aplikasi, organisasi, lokasi, MTD dan recovery commitment | Mapping/provenance/version policy tertulis |
| IMP-03 | Import/export yang konsisten | Kumpulkan workbook manual dan keluaran yang dianggap benar | Sample input → reviewed import → approved report |
| IMP-04 | Kontrak readiness dan field error | Cocokkan backend submit validation dengan FE missing badges | Tidak ada UI menyatakan ready padahal server menolak tanpa penjelasan |
| IMP-05 | Notifikasi in-app | Klarifikasi apakah diperlukan; FE bell masih placeholder | Hanya masuk backlog implementasi setelah kebutuhan disetujui |
| IMP-06 | Integrasi LDAP/HR/BIANCA | Konfirmasi target identity/master dan interface tersedia | Source-of-truth dan acceptance integration jelas |

## Verifikasi yang relevan saat implementasi

- Unit calculator: financial >4bn, equality boundary resmi, earliest horizon tiap trigger, no trigger, category boundary, duration/sentinel/range, DAAT.
- Service/API: permissions, org/record scope, draft/submit distinctions, cross-record children, invalid transitions, concurrent write/decision, revision conflict.
- Workflow: empat peran, same person policy, rejection/resubmit, reminder idempotency, mail failure.
- Import/report: XLS anomalies, actual cells outside dimension, defined-name scope, drawings, overflow, provenance/snapshot, formula-safe text.
- Integrasi: tasks summary/list counts, audit filter, user/master lookup untuk BIA-only, regression SCCA/RA.
- Migration: fresh MySQL upgrade, single head, model/schema parity, serta data-upgrade yang relevan.

Detail cara menjalankan check mengikuti [07](07-development-guide.md). Dokumentasi saat ini belum mengklaim salah satu acceptance di atas sudah lulus.
