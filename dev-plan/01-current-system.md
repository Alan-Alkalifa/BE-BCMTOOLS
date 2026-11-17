# 01 — Sistem backend saat ini

Status: **EXISTING**, baseline 17 November 2026. Dokumen ini adalah peta kerja; detail operasional ada di [README backend](../README.md) dan [CI/CD](../docs/ci-cd.md).

## Arsitektur

```text
Browser → origin frontend → proxy /api → Flask /api blueprint
                                      ├─ MySQL: domain, user, RBAC, audit, outbox
                                      ├─ Redis: server-side session, rate limit, sealing
                                      └─ SMTP: email melalui provider aktif
```

Proxy berbeda menurut lingkungan: Nuxt dev proxy saat lokal, routing middleware Vercel untuk deployment Vercel, nginx pada static production image. Vercel dapat mengirim edge key ke ngrok. Topologi aktual setiap environment perlu dikonfirmasi, bukan disimpulkan dari keberadaan file deploy.

### Stack dari repository

- Python `>=3.12`; CI memakai 3.12.
- Flask `>=3.1,<4`, SQLAlchemy 2, Flask-SQLAlchemy, Flask-Migrate/Alembic.
- MySQL 8.4 pada konfigurasi CI; Redis dan Flask-Session untuk session.
- Pydantic 2 untuk request schema; `Schema` menolak field tambahan.
- Report: openpyxl, lxml, ReportLab dan helper OOXML internal.
- Pytest dan Ruff; versi/range dependency ada di `requirements*.txt` dan `pyproject.toml`.

## Lapisan dan aturan penempatan kode

| Lapisan | Path/pemilik | Tanggung jawab |
|---|---|---|
| Bootstrap | `app/__init__.py:create_app` | Config, extension, blueprint, error handler, CLI |
| Route registration | `app/api/__init__.py` | Import modul route ke `api_bp`, prefix `/api` |
| HTTP | `app/api/<domain>/` | Request, guard, schema, serialization, response/download |
| Input | `app/schemas/<domain>/`; `app/schemas/common.py` | Bentuk payload, trim, panjang teks, extra forbidden |
| Domain | `app/services/<domain>/` | Aturan bisnis, kalkulasi, workflow, laporan |
| Persistensi | `app/models/<domain>/`; `app/models/__init__.py` | Relasi SQLAlchemy; semua model diimpor agar dikenali migrasi |
| Perubahan DB | `migrations/versions/`, `migrations/data/` | Schema dan seed/versioned config |
| API specification | `app/docs/openapi.yaml` | Spec yang diperiksa oleh `tests/test_docs.py` |
| Test | `tests/<domain>/` | Service, API, scoring, workflow, import, report |

Jangan memindahkan logika domain ke route karena contoh endpoint tertentu panjang. Kalkulator scoring yang ada dipisah agar bisa diuji tanpa HTTP.

## Modul dan kemampuan

| Modul | Kemampuan yang ditemukan | Titik masuk penting |
|---|---|---|
| Auth/HR | Local password, reset/invitation, profile, photo, HR import, supervisor, role | `app/auth.py`, `services/auth/`, `models/auth/user.py` |
| Administration | User, role, permission, menu DB, SMTP, audit, master aplikasi | `services/admin/`, `api/admin/` |
| SCCA | Assessment aplikasi, rating CIA/potential loss, interdependency, recovery, approval, monitoring, renewal, import/migration, Excel/PDF | `services/scca/`, `models/scca/`, `api/scca/` |
| RA HO/Branch | Location risk assessment, hazard rating, sign-off, versioned config, monitoring, renewal, import, laporan | `services/ra/`, `models/ra/`, `api/ra/` |
| Location | Building/branch, contacts, occupants, recovery team, call tree, map, disaster, guidebook, BMKG | `models/ra/location.py`, `services/ra/locations.py`, `services/ra/crisis.py` |
| Task Management | Agregasi approval/renewal/building/disaster; ringkasan Home | `services/tasks.py`, `api/tasks/tasks.py` |
| BIA | Belum ditemukan sebagai modul | Rencana ada di dokumen `02`–`05` |

Lokasi menyimpan data profil yang dipakai lintas siklus RA; RA assessment adalah satu siklus penilaian. RA HO dan Branch memakai domain bersama dengan pembatasan `kind` dan permission terpisah.

## Auth, permission, dan akses record

- Identitas saat ini: username=email lowercase dan password lokal. `auth_provider=ldap` sudah ada, tetapi integrasi login LDAP belum lengkap; lihat `services/auth/users.py`.
- Cookie session `HttpOnly`; session dan CSRF server-side. Write pada endpoint terproteksi memakai `X-CSRF-Token`.
- `app/auth.py:require_permission(*codes)` berarti **salah satu** code cukup. Jika bisnis butuh A **dan** B, tambah pemeriksaan eksplisit.
- Permission catalogue: `services/admin/rbac.py:PERMISSIONS`; role grant dan menu default di file yang sama. Menu disimpan di DB dan disinkronkan tanpa menimpa semua kustomisasi admin.
- Permission modul tidak otomatis memberi hak seluruh record. Contoh SCCA: `services/scca/access.py:permissions` dan `visible_to` membatasi assessor, contributor, signer, view-all, serta access-scope.
- Response detail assessment menyertakan kemampuan seperti `can_edit`, `can_submit`, `can_decide`; UI mengikutinya, server tetap menegakkan.
- Guard memuat ulang user dan permission version; deactivation/role change dapat berpengaruh pada request berikutnya.

## Domain existing yang relevan untuk BIA

| Data | Fakta saat ini | Implikasi |
|---|---|---|
| User/organisasi | `User` punya employee ID, directorate, sub_directorate, org_group, division, org_level, supervisor | Bisa menjadi sumber identitas; belum merupakan master organisasi mandiri dengan stable org ID |
| Aplikasi | `Application` ada tanpa SCCA; final SCCA memperbarui karakteristik master | Kandidat referensi BIA, tetapi sumber resmi BIA masih OPEN |
| Recovery aplikasi | `services/admin/applications.py:characteristics` mengambil latest final SCCA, fallback master | Kandidat snapshot RTO/RPO dengan provenance |
| Lokasi | `RaLocation` punya code permanen, kind, status aktif/approval, organisasi dan alamat | Kandidat lokasi utama/alternatif; WFH/Hyspace pada Excel bukan selalu satu gedung fisik |
| Divisi/occupant | `RaDivision.mtd`, `critical_rating`; occupant merujuk division | Saat ini data RA ini dikelola tersendiri, belum otomatis diturunkan dari BIA |
| Task | `MODULES=(scca,ra,ra_branch,location)` | Penambahan BIA memerlukan perubahan agregator dan FE types, bukan hanya menu |

## Workflow, report, dan email

- SCCA: `draft → in_approval → final`; rejection kembali ke draft. Recall sudah dihapus dari alur aktif meskipun event/type lama masih ada.
- Workflow/config/signers SCCA dan RA kaya aturan domain. Reuse pola, bukan menganggap sudah ada workflow engine generik.
- SCCA/RA punya konfigurasi versioned dan mekanisme publikasi empat-mata. Sebagian setting live; jangan menyebut semuanya immutable.
- Downloads resmi SCCA dan RA dibatasi status final/approved oleh server, bukan hanya tombol.
- `services/reports/xlsx_template.py` mengedit OOXML agar drawing/control tidak hilang, mengevaluasi cached formula, dan mempertahankan paket template.
- `services/reports/formula_engine.py` dirancang untuk workbook SCCA/RA. Dukungan defined name, external reference, dan fungsi BIA wajib dianalisis sebelum reuse.
- Audit umum: `AuditEvent`; activity domain ditulis melalui service masing-masing. Email disimpan dalam outbox; kegagalan SMTP tidak seharusnya membatalkan keputusan assessment yang sudah committed.
- Reminder SCCA/RA dijalankan CLI/scheduler. Task Management mengagregasi pekerjaan, bukan mengirim reminder.

## Batas keyakinan

Keberadaan test tidak berarti semuanya sedang lulus. Konfigurasi deployment tidak membuktikan environment itu aktif. Source baru lebih dipercaya dibanding contoh path lama README, misalnya struktur model SCCA sekarang berupa folder. Evaluasi perbaikan modul existing harus memakai skenario bisnis yang dapat direproduksi, bukan asumsi ada bug.
