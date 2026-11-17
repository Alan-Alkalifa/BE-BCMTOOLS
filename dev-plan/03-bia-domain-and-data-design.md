# 03 — Domain BIA dan kandidat desain data

Status: **PROPOSED**, kecuali bukti workbook/konfirmasi yang dirujuk. Belum ada migrasi atau model BIA. **Unit satu assessment masih OPEN**; jangan membuat constraint satu-BIA-per-Group berdasarkan dokumen ini.

## Istilah dan pemisahan makna

| Istilah | Makna kerja |
|---|---|
| BIA assessment | Satu dokumen/siklus penilaian; unit ownership dan period belum diputuskan |
| Business Function | Aktivitas/fungsi bisnis yang diukur dampaknya; memiliki stable identity terpisah dari urutan baris |
| Suggested MTD | MTD dari penilaian dampak; pada Excel dipilih manual mengikuti panduan |
| Expected MTD | MTD yang ditetapkan bisnis/regulator; tidak lebih lama dari Suggested MTD menurut panduan |
| Business Function Category | Business Critical / Important / Others; **bukan** lima kategori aplikasi SCCA |
| RTO | Waktu recovery sistem/aplikasi, tidak identik dengan MTD fungsi |
| RPO | Titik kehilangan data yang ditoleransi; token/waktu, bukan otomatis durasi backlog |
| DAAT | Expected MTD dikurangi system RTO dan waktu clearing backlog |
| Planned capacity | Persentase layanan/aktivitas BAU selama disruption; bukan persentase headcount |
| Upstream/downstream | Pihak/fungsi pemicu aktivitas/penerima output; dapat internal atau eksternal |

## Kandidat aggregate dan entity

Nama di bawah adalah calon nama; field final mengikuti keputusan bisnis dan kontrak bersama FE.

| Entity/table usulan | Isi utama dan relasi |
|---|---|
| `BiaAssessment / bia_assessments` | Ref no, period, reason, status, policy/template version, owner, organization snapshot, dates, renewal source, concurrency revision |
| `BiaParticipant` | Creator/coordinator/alternate/contributor jika model kolaborasi memerlukannya |
| `BiaPersonnelSummary` | Grade code/label/count; aggregate pada assessment, chart attachment terpisah |
| `BiaBusinessFunction` | Assessment FK, stable function identifier, seq, name, description, Suggested/Expected MTD, computed category, capacity |
| `BiaImpactPoint` | Function FK, horizon code, cumulative loss Decimal, regulatory/customer score; unique function+horizon |
| `BiaItDependency` | Function FK, application FK nullable, Others name, source snapshot, RTO/RPO, workaround, backlog, usage, DAAT, gap explanation |
| `BiaNonItDependency` | Function FK, direction, internal reference/external party/NA, capacity type/value, MTD, SLA, outsourcing/material flags, mitigation |
| `BiaRecoveryStrategy` | Function FK, staff/resources, alternate strategy, vital records dan lokasi |
| `BiaCriticalTiming` | Function FK, frequency, timing/deadline, activity; jumlah timing per fungsi OPEN |
| `BiaSignoff` / `BiaApprovalEvent` | Assigned user dan snapshot per peran, status/decision; immutable event trail |
| `BiaAttachment` | Organization chart/evidence; filename, content type, size, hash, owner/access |
| `BiaPolicyVersion` | Horizon, threshold, guide, allowed values, kategori; tingkat konfigurabilitas OPEN |
| `BiaNotice` / setting | Idempotency reminder/renewal jika fitur tersebut disetujui |

Jangan membuat tabel baru untuk semua master yang sudah ada tanpa keputusan ownership. `DB_Group`, `DB_Function`, `DB_Apps` adalah proyeksi Excel; tidak otomatis perlu tiga tabel dengan struktur sama.

### Relasi konseptual

```text
Assessment ── N BusinessFunction ── N ImpactPoint
    │                    ├──────── N ITDependency ── ? Application / source SCCA
    │                    ├──────── N NonITDependency ── ? Org/party/function
    │                    ├──────── 1 RecoveryStrategy
    │                    └──────── N CriticalTiming (cardinality perlu konfirmasi)
    ├── N Personnel rows
    ├── N Signoff + ApprovalEvent
    └── N Attachment
```

## Representasi durasi, capacity, dan money

**Usulan:** simpan canonical code serta normalisasi bertipe, tidak menghitung langsung dari label Excel.

- Money: Decimal dengan precision/scale dan maksimum yang disepakati; `0` valid dan berbeda dari null.
- Durasi: nilai normalisasi menit/jam untuk perbandingan; label asli disimpan pada provenance/import.
- `NA`, `SLA`, `unknown`, `not_used` bukan durasi nol. Buat discriminator/status yang eksplisit.
- RTO range: pertahankan lower/upper atau raw value; strategi perhitungan konservatif upper-bound masih PROPOSED, bukan aturan disahkan.
- Capacity: `percent` 0–100, `sla`, `na`, `unknown`; nilai numerik hanya untuk percent.
- RPO: pertahankan token yang diakui, misalnya LST/LSB/LDB; jangan normalisasi token menjadi durasi tanpa definisi resmi.
- Hari/minggu: kalender atau jam kerja, timezone, akhir pekan/libur dan rounding harus diputuskan sebelum konversi.

## Register aturan calon

| ID | Aturan | Bukti/status | Perlakuan yang diusulkan |
|---|---|---|---|
| BIA-R01 | Delapan impact horizon | EXCEL Part 1 | Versioned ordered horizon |
| BIA-R02 | Suggested MTD: earliest financial >4bn / regulatory=3 / customer=3; fallback 4w | EXCEL image2 | Backend menghasilkan suggestion+trigger; manual override menunggu keputusan |
| BIA-R03 | Expected MTD ≤ Suggested MTD | EXCEL Part 2A | Cross-field submit check setelah normalisasi disetujui |
| BIA-R04 | Category diturunkan dari Expected MTD | EXCEL lookup+image3 | Server-computed; client tidak bebas mengubah |
| BIA-R05 | DAAT = Expected MTD − RTO − backlog | EXCEL header/comment | Hitung hanya saat operand valid/comparable; keluarkan alasan jika unavailable |
| BIA-R06 | RTO ≥ MTD perlu penjelasan/workaround | EXCEL note | Warning/justification, tingkat blocking OPEN |
| BIA-R07 | RTO > MTD + no workaround + full dependency → critical-gap explanation wajib | EXCEL header | Submit validation per dependency |
| BIA-R08 | Dependency capacity lebih rendah atau MTD lebih lama perlu mitigation | EXCEL Part 2B | Bandingkan numerik yang valid; NA/SLA jalur tersendiri |
| BIA-R09 | Vital record+location mandatory untuk Business Critical | EXCEL Part 3 | Conditional required di submit |
| BIA-R10 | Planned capacity bukan staff ratio | EXCEL image7 | Staff required input dengan justifikasi bila perlu |
| BIA-R11 | Business function lintas bagian adalah entity sama | EXCEL formula propagation | Stable FK/ID; rename/reorder tidak memutus relasi |
| BIA-R12 | Empat peran sign-off | CONFIRMED | Kandidat kode: coordinator, group_head, head_of, bcm_head; tahap digital OPEN |

Tambahan usulan validasi teknis: scores integer 1–3; headcount/resource nonnegative integer; amount nonnegative; unique horizon; cegah cross-assessment child-ID injection. Monotonic cumulative loss dan perlakuan impact turun sepanjang horizon perlu klarifikasi, bukan langsung diblokir.

## Ownership dan snapshot

- Assessment final sebaiknya memakai snapshot identitas organisasi, lokasi, signer, dan recovery commitment agar perubahan master tidak mengubah laporan lama.
- FK tetap berguna untuk navigasi/provenance. FK saja tidak cukup merepresentasikan data saat assessment disetujui.
- Jika SCCA menjadi sumber: simpan application ID, source final SCCA ID/ref/date, kategori dan RTO/RPO saat dipilih. Pengguna belum menyetujui sumber ini.
- Jika BIA menjadi sumber `RaDivision.mtd/critical_rating`: butuh aturan agregasi ketika satu divisi/group punya banyak fungsi dan BIA, plus mapping kategori BIA ↔ rating RA. Tidak ada write-back otomatis saat ini.
- Group pada workbook tidak boleh dicocokkan ke `User.division` hanya karena label mirip. Stable org directory/reorganization policy masih OPEN.

## Siklus hidup dan konsistensi

Usulan mengikuti pola assessment existing: draft dapat belum lengkap; submit memvalidasi seluruh bagian yang tersimpan; approval membekukan konten; final menjadi snapshot; renewal membuat siklus baru. Rejection, resubmit, cancellation, dan final correction wajib dirinci bersama pemilik proses.

Concurrency revision/optimistic lock, atomic submit/decision, nomor referensi unik, dan duplicate-open-assessment rule harus dirancang sebelum multi-user UAT. Helper nomor existing `services/common.py:next_ref_no` memakai pencarian nomor terakhir; jangan menganggap sendirinya sudah menangani request serentak.

## Keputusan yang memblokir migrasi final

Unit assessment; stable organization/function ID; period/renewal; jumlah fungsi/dependency/timing; source master; normalisasi durasi/RTO range; siapa boleh edit/submit/approve; model dokumen final dan legacy import. Lihat [register pertanyaan](06-decisions-and-open-questions.md).
