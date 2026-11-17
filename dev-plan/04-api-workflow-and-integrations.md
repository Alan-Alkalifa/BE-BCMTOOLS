# 04 — API, workflow, dan integrasi BIA

Status: **PROPOSED**. Semua `/api/bia/*` dan permission `bia.*` di dokumen ini **belum tersedia**. Tujuannya memberi bahan pembahasan kontrak sebelum coding FE/BE.

## Konvensi existing yang dipertahankan

- Same-origin `/api`, cookie session, CSRF untuk write.
- Request schema menolak field asing; 422 memakai `{"error":"validation_failed","details":{"field":"message"}}`.
- 401 unauthenticated; 403 forbidden/password-change/CSRF; 404 missing; 409 conflict/status tidak cocok.
- List memakai `items,page,per_page,total,pages`; query search/filter server-side. Jangan memberi FE seluruh data untuk menyaring akses sendiri.
- Detail mengembalikan permission record; backend mengontrol computed fields, actor dan status.
- Timestamp UTC untuk storage/API, WIB untuk tampilan; date-only dibedakan dari timestamp.

## Calon endpoint

| Method | Path usulan | Tujuan |
|---|---|---|
| GET | `/api/bia/config` | Allowed values, horizon, guides, policy/template version |
| GET/POST | `/api/bia/assessments` | List terotorisasi / create draft |
| GET/PUT | `/api/bia/assessments/{id}` | Detail / header dan organization/personnel sesuai kontrak |
| POST | `/api/bia/assessments/{id}/functions` | Tambah fungsi |
| PUT/DELETE | `/api/bia/assessments/{id}/functions/{function_id}` | Edit/hapus fungsi draft beserta kebijakan child data |
| PUT | `/api/bia/assessments/{id}/functions/{function_id}/impacts` | Simpan impact timeline |
| PUT | `/api/bia/assessments/{id}/functions/{function_id}/it-dependencies` | Simpan kumpulan dependency IT |
| PUT | `/api/bia/assessments/{id}/functions/{function_id}/non-it-dependencies` | Simpan dependency non-IT |
| PUT | `/api/bia/assessments/{id}/functions/{function_id}/recovery` | Simpan strategi dan resource |
| PUT | `/api/bia/assessments/{id}/functions/{function_id}/critical-timings` | Simpan timing |
| POST | `/api/bia/calculate` | Preview tanpa persist, menggunakan policy version eksplisit |
| GET | `/api/bia/assessments/{id}/readiness` | Missing/blocking/warnings berdasarkan data tersimpan |
| PUT | `/api/bia/assessments/{id}/signoffs` | Assignment signer sesuai empat peran |
| POST | `/api/bia/assessments/{id}/submit` | Atomic readiness check, freeze, mulai workflow |
| POST | `/api/bia/assessments/{id}/approve` | Keputusan signer yang sedang mendapat giliran |
| POST | `/api/bia/assessments/{id}/reject` | Return dengan alasan menurut policy |
| POST | `/api/bia/assessments/{id}/renew` | Siklus baru, jika fitur renewal disepakati |
| GET | `/api/bia/assessments/{id}/report.xlsx` atau `.pdf` | Report dari snapshot; status download perlu disepakati |
| POST | `/api/bia/import/preview` | Parse workbook, mapping, warning; tanpa membuat assessment |
| POST | `/api/bia/import/commit` | Commit hasil review dengan referensi preview yang tervalidasi |

Pilih satu strategi save: per-function endpoints di atas **atau** bulk per-tab dengan daftar function IDs. Jangan menerapkan keduanya tanpa kebutuhan. Semantik replace-versus-patch, deletion, ordering, revision check, dan retry perlu tertulis pada OpenAPI final.

### Response tambahan yang dianjurkan

Detail: `policy_version`, `template_version`, `revision`, `permissions`, organization/source snapshot, functions dengan stable IDs, signoffs dan events.

Readiness usulan:

```json
{
  "ready": false,
  "blocking": [{"code": "vital_record_required", "function_id": 42, "section": "recovery", "field": "vital_records", "message": "Complete the vital records."}],
  "warnings": [],
  "counts_by_section": {"recovery": 1}
}
```

Ini bukan pengganti format 422 existing; adapter menghubungkan field-path 422 ke section/function. Putuskan presisi money (string decimal atau JSON number) dan durasi bertipe dalam kontrak FE/BE.

## Permission dan akses record

Calon katalog: `bia.access`, `bia.create`, `bia.view_all`, `bia.monitor`, `bia.approval.manage`, `bia.report.download`, `bia.config.view/manage/publish`, `bia.import`. Granularitas masih perlu disepakati.

Langkah implementasi: tambahkan catalogue, default grants yang disetujui, DB menus, route guards, object-level policy, kemudian tests. Default Administrator mendapat seluruh permission melalui sync existing; perlu keputusan grant role lain.

Field kemampuan calon: `can_view,can_edit,can_submit,can_decide,can_download,can_renew`; comment scope hanya ditambahkan jika review comment dibutuhkan.

## Workflow digital: empat peran sebagai dasar

| Peran Excel | Pertanyaan implementasi |
|---|---|
| BCM Coordinator/RTF — Dibuat oleh | Creator otomatis, editor, submitter, atau approval step terpisah? |
| Group Head/IMT — Mengetahui | Apakah approval wajib, dapat diganti/delegasi, dan siapa kandidatnya? |
| Head of — Disetujui | Jabatan/level organisasi yang dimaksud dan kewenangan lintas unit? |
| BCM Head — Diterima | Final approval atau acknowledgement/receipt setelah approval selesai? |

**Usulan alur**, belum keputusan: draft → submit oleh coordinator → Group Head → Head of → BCM Head → final. Empat kotak tidak boleh otomatis diubah menjadi empat approver tambahan di luar pembuat.

Harus diputuskan: sequential/parallel, user yang memegang >1 peran, self-approval, alternate coordinator, rejection kembali ke langkah mana, reset keputusan saat resubmit, reassign/on-behalf+evidence, dan siapa membuka final correction. Pola SCCA no-recall tidak otomatis menjadi aturan BIA.

Setiap transisi perlu transaksi konsisten, pemeriksaan status/actor terkini, audit, dan event. Email kegagalan tetap dapat dilacak dan diretry setelah domain commit. Duplicate approve/submit harus ditangani, bukan membuat dua event/dua langkah aktif.

## Matriks integrasi

| Area | Existing | Kerja yang perlu dipertimbangkan |
|---|---|---|
| Organization/HR | `User` HR fields dan supervisor | BIA ownership, validasi organisasi, historical snapshot, org restructuring |
| Applications/SCCA | `services/admin/applications.py:characteristics` | Jika disetujui: endpoint lookup terotorisasi bagi BIA, provenance final SCCA, Others handling |
| User picker | `/api/users` menerima filter permission; daftar permission dikenali server | Tambahkan BIA pada guard/filter allowlist; pengguna BIA-only harus bisa memilih signer tanpa diberi akses SCCA/RA |
| Locations/RA | `RaLocation`, final RA dan profile | Lokasi utama/alternatif, pilihan nonfisik, RA questionnaire; lookup BIA-only jangan tergantung hak edit RA |
| Divisions/occupants RA | MTD/critical rating dikelola di RA config | Jika BIA memberi input: mapping org, agregasi banyak fungsi, kapan sync, approval perubahan |
| Task Management/Home | `services/tasks.py`; FE `useTasks.ts` | Tambah module key, access/overseer, task mapping, summary counts, links; hindari double count |
| Audit | `AuditEvent`; filter `kind` per domain | Tambah `bia.*`, response/filter FE, preserve change detail, link resolver |
| Email/reminders | SMTP/outbox; CLI SCCA/RA | BIA template, recipients, sending window, idempotency, job terdaftar; jangan mengira otomatis tercakup |
| Config/version | SCCA/RA versioned config | Pilih versioned BIA policy minimum; admin editor penuh belum otomatis bagian MVP |
| Report | `XlsxTemplate`, `XlsxEditor`, formula engine | Defined-name support, IFERROR, source-map, gambar dan broken reference perlu spike khusus |
| BIANCA | Hanya komentar Excel | Discovery system owner/interface/export; belum ada integrasi disepakati |

## Import/export

1. Tetapkan template identity dan accepted variants berdasarkan sheet/heading/hash, bukan filename saja.
2. Preview tampilkan sumber sheet/cell, hasil normalisasi, unresolved master, warning, dan blocking issues.
3. Jangan percaya formula cached value sebagai kebenaran tunggal; hitung ulang domain dengan policy yang disetujui.
4. Imported signatures/nama pada workbook bukan otomatis bukti keputusan digital. Tentukan legacy-final import tersendiri jika diperlukan.
5. Preview token/artefact harus mengikat file hash, opsi mapping, user, dan masa berlaku; commit jangan mempercayai payload preview yang diedit client.
6. Export wajib memuat semua fungsi/dependency atau gagal jelas bila melampaui kapasitas layout; tidak boleh silent truncation.
7. Golden fixtures minimal: 1 fungsi lengkap, >10 fungsi, 30 fungsi, fungsi 25 tanpa fungsi 26, RTO range/NA, Others app, gap dependency, dan file legacy jika tersedia.
8. Workbook asli tetap acuan; perubahan formula/label/map export diberi catatan dan validasi pemilik proses.
