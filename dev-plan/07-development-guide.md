# 07 — Panduan kerja backend untuk sesi berikutnya

## Urutan membaca sebelum mengubah kode

1. [Index](README.md) dan [keputusan](06-decisions-and-open-questions.md).
2. [Peta sistem](01-current-system.md), lalu dokumen domain yang terkait task.
3. Untuk BIA: [bukti workbook](02-bia-workbook-analysis.md) → [data/rules](03-bia-domain-and-data-design.md) → [kontrak](04-api-workflow-and-integrations.md).
4. Source/tests terdekat; jangan memperlakukan dokumen ini sebagai pengganti pembacaan kode terkini.
5. Frontend [contract integration](../../FE-BCMTOOLS/dev-plan/03-api-contract-and-integration.md) bila response berubah.

## Peta perubahan lazim

| Task | Lokasi yang biasanya terdampak |
|---|---|
| Tambah field assessment | Model, migration, request schema, service validation, serializer API, OpenAPI, FE types/form/report |
| Ubah scoring/policy | Pure calculator, config version/seed, golden fixtures, report output, preview FE |
| Tambah action workflow | Access policy, service transition/event, API, schema, notification/outbox, task mapping, FE action/history |
| Tambah module/menu | RBAC catalogue/grants/menu sync, route/model imports, task summary, FE menu icon registry dan page guard |
| Tambah import | Parser+preview, source-cell warnings, canonical mapping, authorized commit, fixtures/report round-trip |

## Konvensi

- Folder domain sama di `api`, `models`, `schemas`, `services`, `tests`.
- Python snake_case; tabel prefiks domain; migration mengikuti timestamp+revision+slug existing.
- Pure calculator tanpa request/session/DB; service domain tidak membaca request body langsung.
- Actor/owner/permission/computed fields dari server, bukan client.
- Schema berbasis `app/schemas/common.py:Schema`; optional draft tidak otomatis optional saat submit.
- Audit dan mutation terkait dijaga dalam transaksi konsisten; side-effect email mengikuti pola domain/outbox existing.
- Reuse `sanitize`, helper report, pagination dan access patterns setelah menilai kecocokan domain.
- Jangan membuat workflow engine lintas domain sebagai prasyarat BIA tanpa kebutuhan terbukti; SCCA/RA memiliki aturan spesifik.

## Menjalankan dan memverifikasi

Command berikut berasal dari README/CI repository; jalankan pada environment development yang sesuai. Detail setup dan secret ada di README dan `.env.example.*`, bukan disalin dari `.env` aktif ke dokumentasi.

```powershell
# Root backend, bila stack development memang hendak dijalankan
docker compose up --build

# Pemeriksaan yang dipakai CI, setelah dependencies tersedia
ruff check .
ruff format --check .
pytest -q

# Contoh targeted regression untuk perubahan SCCA
pytest -q tests/scca/test_scca_calculator.py tests/scca/test_scca_approval.py

# Dalam container development
docker compose exec backend pytest
```

CI `.github/workflows/ci.yml` juga menguji fresh MySQL migration (single head, upgrade, model check), production image dengan MySQL/Redis, health/readiness, dependency audit dan secret scan. Test unit menggunakan SQLite in-memory, session CacheLib, SMTP fake; jangan menyatakan setara MySQL hanya karena unit test lulus.

Untuk dokumentasi saja: cek path/link, ketepatan source evidence, status confirmed/proposed, dan konsistensi FE/BE. Tidak perlu menjalankan seluruh suite aplikasi untuk perubahan Markdown.

## Definition of done perubahan fitur

- Aturan bisnis dan edge case yang dipakai tertulis/disetujui; OPEN tidak diam-diam dijadikan keputusan.
- Model/migration/schema/service/API/spec/FE contract konsisten untuk bagian yang berubah.
- Server menegakkan record scope dan status; UI bukan satu-satunya pembatas.
- Test bermakna untuk kalkulasi, transition, integration atau regresi yang berisiko; hasil nyata dicatat.
- Report/import/task/audit diperiksa bila data/action terkait ikut berubah.
- Dev-plan diperbarui dengan keputusan, implementasi path dan verification; backlog ditandai sesuai keadaan nyata.

## Prompt pembuka yang dapat dipakai kembali

> Baca `dev-plan/README.md`, `dev-plan/06-decisions-and-open-questions.md`, dan dokumen task terkait. Cocokkan dengan source terkini. Kerjakan [task] pada backend dan perbarui kontrak FE yang terdampak. Bedakan existing, confirmed, proposed, dan open; dokumentasikan keputusan baru serta jalankan check yang relevan.
