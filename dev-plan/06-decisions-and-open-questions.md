# 06 — Decision log dan pertanyaan discovery

**Update:** implementasi terkini dijelaskan pada [08](08-bia-implementation-and-operations.md). D01/D02 adalah konteks awal dan telah dipersempit oleh keputusan berikut.

Dokumen kanonis keputusan lintas FE/BE. Tanggal awal: **17 November 2026**. Pertanyaan dapat dijawab bertahap memakai ID, contoh `Q01: ...`. Jangan menganggap opsi/rekomendasi sebagai jawaban pengguna.

## Jawaban yang sudah dikonfirmasi

| ID | Jawaban pengguna | Implikasi |
|---|---|---|
| D01 | Cakupan: **BIA dan penyempurnaan lain** | Dokumentasi mencakup baseline semua domain dan rencana BIA |
| D02 | Prioritas: aturan bisnis/approval, integrasi antarmodul, import/export Excel, alur/tampilan | Keempat track relevan; urutan dan target rilis belum ditetapkan |
| D03 | Unit satu dokumen BIA: **belum diputuskan** | Tidak mengunci schema/uniqueness per Group |
| D04 | File `Template_BIA_Ver2.4 (5).xlsx` adalah acuan | Isi file, termasuk gambar/komentar, dipakai; label versi tetap perlu penamaan konsisten |
| D05 | Sumber aplikasi/RTO/RPO BIA: **belum diputuskan** | Integrasi Applications/latest final SCCA masih usulan |
| D06 | Approval: **ikuti empat peran Excel** | Coordinator/RTF, Group Head/IMT, Head of, BCM Head sebagai basis; tahap/urutan digital belum final |
| D07 | Hubungan BIANCA: **belum diketahui** | Tidak mengasumsikan replacement/integration |
| D08 | Tugas khusus **BIA**, tahap sekarang parameter dan template approval | Pengembangan penuh SCCA/RA berada di luar scope tugas |
| D09 | Kategori personel dan rentang U dapat ditambah/dikurangi; nama mengikuti Excel **Executive–Manager U6–U9** | Kategori/rentang disimpan dinamis, kode published dipertahankan dan dapat dinonaktifkan |
| D10 | Referensi seluruh parameter adalah workbook yang diberikan | Konfigurasi, guide dan pilihan mengacu workbook; batas semantik/format divalidasi |
| D11 | Kedua approval diperkirakan dibutuhkan, otoritas organisasi belum diketahui | Approval publikasi dua-orang diimplementasikan mengikuti pola existing; grant role bisnis perlu keputusan |
| D12 | Pengguna menyetujui eksekusi setelah analisis branch terbaru | Implementasi memakai namespace `bianca`, konfigurasi versioned dan kompatibilitas data existing |
| D13 | Implementasi rekan membuat BIA per Group dari profil pembuat | Diikuti secara teknis; keputusan formal pemilik proses mengenai unit assessment masih perlu konfirmasi |
| D14 | Graphify dievaluasi atas permintaan pengguna | Belum diperlukan untuk task saat ini; tidak diinstal |
| D15 | 18 November: revisi enam area BIA Configuration; workbook terisi menjadi referensi pelengkap, SCCA menjadi contoh UI/logika | Export personnel, kelengkapan lists/impact, ID-value-type, panduan terbaca, dan perbandingan versi eksplisit |

Interpretasi implementasi D15: **value** adalah nilai pilihan yang disimpan; **data type** adalah tipe nilai tersebut. Pengguna belum mengonfirmasi istilah dari atasannya, sehingga keduanya ditampilkan terpisah. Q10 (customer tepat 20%) dan ketidakjelasan boundary band loss tetap OPEN. Workbook terisi telah tersedia (Q15), tetapi keberadaan file tidak menyatakan persetujuan aturan batas yang belum dijelaskan.

## P0 — Jawab sebelum mengunci domain dan workflow

| ID | Pertanyaan | Dampak |
|---|---|---|
| Q01 | Satu BIA per Group, Sub Direktorat, Business Function, atau kombinasi lain? Apakah satu dokumen bisa mencakup banyak lokasi? | Aggregate/ownership/constraint |
| Q02 | Siapa pemilik proses BIA dan siapa yang mengesahkan aturan/formula di aplikasi? | Sign-off spesifikasi dan UAT |
| Q03 | Apa urutan rilis dan 3 masalah paling mengganggu pada aplikasi existing? Berikan contoh langkah, hasil sekarang, dan hasil yang diharapkan. | Prioritas empat track D02 |
| Q04 | Siapa membuat, mengedit, membantu input, dan submit BIA? Coordinator dan alternate dapat bekerja bersamaan? | Collaboration/permissions |
| Q05 | Empat peran Excel: pembuat cukup submit atau harus sign sendiri? Group Head → Head of → BCM Head berurutan? BCM Head approval atau acknowledgement? | State machine |
| Q06 | Siapa tepatnya jabatan “Head of”, Group Head/IMT dan RTF? Sumber kandidat signer dari HR hierarchy, default admin, atau manual picker? | Assignment |
| Q07 | Bolehkah satu orang memegang beberapa peran, menyetujui dokumen yang dibuat sendiri, atau alternate menggantikan coordinator? | Separation of duties |
| Q08 | Saat ditolak: kembali draft seluruh dokumen atau hanya section? Apakah approval sebelumnya diulang? Boleh recall/cancel? | Rejection/resubmit |
| Q09 | Apakah aturan Suggested MTD di gambar SOP BIA 2026 disetujui untuk auto-calculation: earliest loss >Rp4bn / A=3 / B=3, else 4w? Bagaimana tepat Rp4bn? | Calculator |
| Q10 | Dampak customer tepat 20% masuk skor 2 atau 3? Bagaimana definisi denominator customer terdampak? | Boundary rating |
| Q11 | Hari/minggu dikonversi menjadi jam kalender atau jam/hari kerja? Ada 24x7, jam operasional, holiday dan timezone khusus? | Semua comparison dan DAAT |
| Q12 | RTO range seperti 2–6 jam memakai batas atas, nilai lain, atau perlu komitmen tunggal? Bagaimana NA/SLA/unknown? | Gap/DAAT/category |
| Q13 | Aplikasi/RTO/RPO BIA bersumber dari master existing, final SCCA, daftar DR IT, atau master BIA? Others boleh disimpan dan siapa memverifikasi? | Source of truth |
| Q14 | BIA berlaku per tahun atau rolling date? Kapan wajib review, boleh berapa draft terbuka, dan bagaimana structural change? | Period/renewal uniqueness |
| Q15 | Ada contoh workbook terisi dan disetujui, termasuk semua bagian dan tanda tangan, yang boleh dipakai sebagai golden sample? | Acceptance bisnis/import/report |

## Aturan impact dan recovery

| ID | Pertanyaan |
|---|---|
| Q16 | Suggested MTD boleh diubah manual? Perlu alasan, role khusus, atau approval tambahan? |
| Q17 | Expected MTD lebih lama dari Suggested MTD benar-benar ditolak, atau boleh exception dengan alasan? |
| Q18 | Apakah financial loss cumulative wajib nondecreasing per horizon? Bagaimana koreksi/negative value, estimasi dan rounding IDR? |
| Q19 | Formula financial loss dan justifikasi A/B berlaku satu dokumen atau wajib per fungsi/per horizon? |
| Q20 | Semua delapan horizon wajib diisi untuk fungsi aktif? Bolehkah fungsi tanpa financial loss dengan nilai 0? |
| Q21 | Category hanya lookup diskret master atau boleh semua durasi numerik dengan batas ≤4h/≤24h/>24h? |
| Q22 | Bagaimana penanganan DAAT nol/negatif: warning, blocking submit, exception, atau rencana mitigasi? |
| Q23 | RTO=MTD perlu workaround yang benar-benar tersedia atau cukup justifikasi? Apakah workaround Yes tetap wajib deskripsi/attachment? |
| Q24 | Maksimum fungsi, aplikasi/dependency per fungsi, dan critical timing? Excel 30 fungsi/empat slot IT akan diikuti atau data dinamis? |
| Q25 | “System Usage for Inquiry or Transaction” di header memakai pilihan Minimal/Partial/Full Dependency; perlu kedua konsep sebagai field terpisah? |
| Q26 | Dependency internal menunjuk Group, Business Function, atau keduanya? Apakah unit penerima harus mengonfirmasi capacity/MTD? |
| Q27 | Dependency eksternal yang memakai SLA/NA: dokumen agreement, vendor ID dan materiality perlu bukti? |
| Q28 | Apakah rule capacity/MTD mismatch berlaku sama untuk upstream dan downstream? Exception SLA bagaimana? |
| Q29 | Total staff Part 3 per fungsi boleh overlap? Bagaimana rekonsiliasi terhadap total headcount RA Questionnaire? |
| Q30 | Seats/resource gap hanya ditampilkan, wajib action plan, atau menghalangi submit? |
| Q31 | Vital records dapat banyak per fungsi? Apakah lokasi record fisik/digital dan confidentiality perlu field terpisah? |
| Q32 | Rekomendasi alternate strategy dari kategori mandatory atau hanya saran? WFH/Hyspace/hybrid membutuhkan detail apa? |
| Q33 | Critical timing cukup teks/frekuensi atau perlu tanggal, jam, cutoff, timezone dan banyak occurrence? |

## Organisasi, akses, dan integrasi

| ID | Pertanyaan |
|---|---|
| Q34 | Apakah tersedia master organisasi dengan kode stabil? Bagaimana Group rename/merge/split dan perpindahan fungsi ditangani? |
| Q35 | Apakah pengguna hanya melihat BIA unitnya, seluruh direktorat, atau lintas unit sesuai penugasan? Apa hak BCM Management? |
| Q36 | Apakah coordinator dipilih dari akun BCM Tools, boleh non-user, dan NIK sama dengan employee_id/NIP pada HR? |
| Q37 | Lokasi dari master Buildings existing wajib? Bagaimana WFH, multi-building, floor, reciprocal site dan lokasi belum terdaftar? |
| Q38 | RA Questionnaire harus otomatis memeriksa RA final lokasi atau cukup jawaban manual? Bagaimana jika RA sudah overdue? |
| Q39 | Apakah BIA final mengisi MTD/critical rating pada RA divisions/occupants? Bagaimana agregasi banyak fungsi dan pemetaan kategori? |
| Q40 | Jika SCCA/IT commitment berubah, BIA final tetap snapshot, diberi stale warning, atau wajib review baru? |
| Q41 | Apakah BIA ikut Task Management/Home sejak rilis pertama? KPI yang dibutuhkan dihitung per dokumen, fungsi, Group atau lokasi? |
| Q42 | BIANCA masih dipakai? Siapa system owner, ada API/export, dan apakah BCM Tools mengganti atau bertukar data? |
| Q43 | LDAP/HR integration ditargetkan kapan? Siapa sumber resmi identitas/struktur selama transisi? |

## Approval, reminder, dan laporan

| ID | Pertanyaan |
|---|---|
| Q44 | Review comment dibutuhkan per tab/per fungsi? Siapa dapat berkomentar pada status mana? |
| Q45 | BCM boleh reassign, nudge, approve on behalf? Bukti apa yang wajib, dan siapa boleh melakukan ketika menjadi participant? |
| Q46 | Perlu acknowledgement elektronik, tanda tangan gambar, sertifikat digital, atau cukup account+timestamp+decision? |
| Q47 | Reminder setelah berapa hari kerja? Kalender libur, escalation recipients, sending window dan batas pengulangan? |
| Q48 | Kapan renewal notice dikirim dan siapa yang bertanggung jawab bila coordinator pindah/tidak aktif? |
| Q49 | Final BIA boleh dikoreksi, dibatalkan, atau hanya diganti versi/siklus baru? Siapa otoritasnya? |
| Q50 | Import diperlukan pada rilis pertama? Berapa volume dan variasi template? Import membuat draft atau boleh membawa dokumen final lama? |
| Q51 | Bagaimana membuktikan sign-off dokumen legacy, menangani nama signer yang tidak cocok akun, dan mencegah import duplikat? |
| Q52 | Download draft diizinkan dengan watermark atau hanya final? Format wajib Excel, PDF, browser print, dan/atau rekap register? |
| Q53 | Export harus persis layout Excel atau boleh layout dinamis? Bagaimana >10 fungsi pada Sign Off dan >30 pada semua bagian? |
| Q54 | Koreksi formula fungsi 25, named range rusak, dan label versi pada output boleh dilakukan? Siapa yang menyetujui template keluaran? |
| Q55 | Dokumen final perlu nomor referensi dengan pola apa, retention berapa lama, dan pencarian/rekap historis seperti apa? |

## Pengalaman pengguna dan operasional

| ID | Pertanyaan |
|---|---|
| Q56 | UI tetap Inggris seperti design system existing, Indonesia seperti sebagian template, atau bilingual? |
| Q57 | Save manual per tab seperti existing atau autosave? Berapa banyak orang dapat mengedit dokumen sama bersamaan? |
| Q58 | Pengguna lebih nyaman tabel matrix seperti Excel atau editor per fungsi dengan ringkasan matrix? Ada kebutuhan copy/paste massal? |
| Q59 | Volume Group, BIA per tahun, fungsi, dependency, attachment dan concurrent users kira-kira berapa? |
| Q60 | Perangkat/browser dan target lebar layar apa yang dipakai? Ada kebutuhan akses dari jaringan bank tanpa internet? |
| Q61 | Lampiran yang diperbolehkan, ukuran maksimum, penyimpanan dan siapa boleh download apa? |
| Q62 | Lingkungan aktif saat ini lokal/Vercel/nginx/server bank? Di mana DEV/UAT/PROD, dan siapa reviewer UAT? |
| Q63 | Notifikasi in-app diperlukan atau email+Task Management cukup? Bell existing masih placeholder. |
| Q64 | Target waktu, milestone demo, definisi MVP, dan kriteria go-live untuk BIA serta penyempurnaan existing? |

## Format pencatatan keputusan berikutnya

Untuk setiap jawaban: ID pertanyaan, keputusan, pemberi keputusan, tanggal, contoh/exception, dampak FE/BE, file spesifikasi terdampak, status implemented/verified. Bila jawaban baru mengganti keputusan lama, catat superseded dan alasannya.
