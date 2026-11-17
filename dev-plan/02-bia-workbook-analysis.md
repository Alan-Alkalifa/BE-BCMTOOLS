# 02 — Analisis workbook BIA resmi

Status: **EXCEL**, dengan konfirmasi pengguna bahwa file ini adalah acuan. Analisis 17 November 2026; file dan SHA-256 ada di [index](README.md). Pembacaan mencakup isi sel, formula mentah/shared formula, named ranges, validation, hidden sheet/row, komentar, drawing text, dan tujuh gambar tertanam. Tidak dilakukan recalculation melalui Microsoft Excel atau pembaruan external link.

## Temuan utama

1. Ada **20 sheet: 11 visible dan 9 hidden**.
2. Label versi: nama file `Ver2.4`, banyak judul sheet `ver 4.1`, beberapa drawing masih `Ver 4.0`. Simpan identitas template terpisah dari policy version.
3. Part 1 menyediakan 30 fungsi bisnis; Sign Off Page hanya merangkum 10, Appendix 30. Ini keterbatasan layout yang perlu diselesaikan, bukan otomatis batas aplikasi.
4. Suggested MTD adalah input dropdown pada `Part 1 Impact Assessment!U10:U69`, bukan hasil formula otomatis pada sel tersebut.
5. Panduan penentuan MTD dan beberapa matriks ada sebagai **gambar**, sehingga pembacaan sel saja tidak cukup.
6. Ada 320 defined-name entries, termasuk scope lokal/duplikat dan beberapa `#REF!`; dua external-link XML beserta relationship-nya. Jangan mengandalkan semua named range valid.
7. Komentar Part 2A menyebut aplikasi **BIANCA** untuk perhitungan DAAT. Pengguna belum mengetahui hubungan BIANCA dengan project ini.

## Inventaris sheet

Nama dipertahankan persis, termasuk ejaan dan spasi akhir.

| # | Sheet | Visible? | Peran |
|---|---|---|---|
| 1 | `Sign Off Page` | Ya | Identitas organisasi, lokasi, coordinator, attestation, sign-off, ringkasan |
| 2 | `MST_Office Location` | Ya | Referensi nama/alamat lokasi; ada opsi non-gedung/WFH |
| 3 | `RA Questionaire` | Ya | Headcount per grade, organization chart, status RA lokasi |
| 4 | `Part 1 Impact Assessment` | Ya | Impact per fungsi dan horizon, Suggested MTD, justifikasi |
| 5 | `DB_Group` | Tidak | Proyeksi/rekap data group |
| 6 | `DB_Function` | Tidak | Proyeksi fungsi, MTD, capacity, critical timing |
| 7 | `DB_Apps` | Tidak | Proyeksi dependensi aplikasi; mapping belum lengkap |
| 8 | `MST_MTD Time` | Tidak | Pilihan Suggested/Expected/UpDownStream MTD |
| 9 | `MST_Generic Value` | Tidak | Yes/No, persentase, NA, SLA |
| 10 | `Part 2a Identify IT Dependency` | Ya | Expected MTD, kategori, aplikasi, RTO/RPO, workaround, backlog, DAAT |
| 11 | `BIA Category` | Tidak | Lookup Expected MTD → kategori fungsi bisnis |
| 12 | `MST System Usage` | Tidak | Minimal/Full/Partial Dependency |
| 13 | `App. Systems` | Ya | Referensi aplikasi, kategori, RTO/RPO; judul menyebut hasil SCCA 2023 |
| 14 | `Master Group` | Tidak | Daftar nama group; bukan hierarchy master yang terhubung ke HR |
| 15 | `Pt2b Identify Non-IT Dependency` | Ya | Upstream/downstream, capacity, MTD, SLA, outsourcing/materiality |
| 16 | `Part 3 Recovery Strategies ` | Ya | Strategi, staffing, seats/peralatan, vital records |
| 17 | `MST Recovery Strategy` | Tidak | Pilihan alternate-site strategy |
| 18 | `Part 4 Critical Timings` | Ya | Deskripsi fungsi kritis, frekuensi, deadline, aktivitas |
| 19 | `MST Frecuency` | Tidak | Pilihan frekuensi, termasuk ejaan/istilah ganda |
| 20 | `Appendix` | Ya | Ringkasan fungsi, kategori, Expected MTD untuk BCM |

## Alur data yang terbukti di template

```text
Sign Off Page → identitas organisasi/lokasi/coordinator
RA Questionaire → headcount total
Part 1 → fungsi + impact timeline + Suggested MTD
Part 2A → Expected MTD + kategori + dependensi IT
Part 2B → planned capacity + dependensi non-IT
Part 3 → capacity/kategori/MTD dari bagian sebelumnya + recovery resources
Part 4 → fungsi/kategori dari bagian sebelumnya + critical timing
Appendix / Sign Off / DB_* → proyeksi data, bukan input mandiri
```

## A. Profil organisasi dan attestation

`Sign Off Page`: Direktorat, Sub Direktorat, Group, deskripsi group, lokasi utama dan alternatif (nama gedung/lantai, alamat), strategi group, BCM Coordinator dan alternate beserta NIK/kontak/email.

Named ranges utama: `Division → D7` (Direktorat), `Department/SubDir → D8`, `Unit → G8`, `Main_Building → G12`, `Alt_Building → G17`. Nama teknis `Division`/`Department` di workbook **tidak sama semantiknya** dengan field `User.division`/`User.department` pada HR.

Alamat utama/alternatif memakai `IFERROR(VLOOKUP(...,'MST_Office Location'!C4:D99,2,FALSE),...)`.

Baris 26–42 tersembunyi, termasuk pertanyaan risk-control dan ringkasan sepuluh fungsi. Hidden bukan berarti otomatis tidak dibutuhkan di aplikasi; konfirmasi dahulu.

Attestation mencakup keakuratan, pembaruan saat perubahan organisasi/lokasi/proses/teknologi/vendor, pertimbangan risiko, sosialisasi BCM, dan review BCP vendor utama.

Empat kotak sign-off (`D44`, `F44`, `D46`, `F46`):

1. Dibuat oleh: BCM Coordinator/RTF.
2. Mengetahui: Group Head/IMT.
3. Disetujui oleh: Head of.
4. Diterima oleh: BCM Head.

**CONFIRMED:** gunakan empat peran ini sebagai dasar. Excel belum membuktikan bahwa semuanya adalah empat tahap approval berurutan atau apakah pembuat ikut mengambil keputusan digital.

## B. Personnel dan RA Questionnaire

- Count grade: Senior Management (U1–U3), Middle Management (U4–U5), Executive–Manager (U6–U9), Non Staff–Staff (U10–U11), Others. Label dapat disesuaikan menurut petunjuk sheet.
- Total `E16 = SUM(E10:E12,E14:E15)`.
- Ada instruksi melampirkan organization chart.
- `G17` Yes/No: Business Continuity Risk Assessment untuk lokasi sudah selesai? Nilai contoh `Yes` dalam template bukan jawaban semua assessment.
- Jangan menyamakan jawaban questionnaire dengan otomatis mengambil status final RA sebelum hubungan antarmodul disepakati.

## C. Impact Assessment

Horizon berurutan: **4 hours, day 1, day 2, day 3, week 1, week 2, week 3, week 4**. Asumsi pada heading: aktivitas berhenti total dari gangguan hingga akhir minggu keempat.

Untuk fungsi ke-n: baris utama `10 + 2(n−1)`, baris customer impact satu baris setelahnya.

| Kolom/range | Isi |
|---|---|
| C10:C69, pasangan merged row | Nama Business Function |
| D:K | Potential cumulative financial loss (IDR) pada delapan horizon |
| M:T, baris utama | Regulatory impact A, skor 1–3 |
| M:T, baris berikut | Customer service impact B, skor 1–3 |
| U, baris utama | Suggested MTD manual/dropdown |
| D70:K70 | Total financial loss per horizon |
| B73 dan blok sekitarnya | Formula/metode financial loss |
| L73/L75 dan blok sekitarnya | Justifikasi regulatory/customer impact |
| L76 | Referensi `IF(B73="","",B73)`; komentar meminta dipertahankan untuk validasi sistem |

### Panduan dalam `xl/media/image2.png`

Teks gambar menyatakan Suggested MTD ditentukan pada **horizon pertama** ketika salah satu terjadi:

- financial loss **lebih dari IDR 4 billion**; atau
- regulatory impact **3**; atau
- customer service impact **3**.

Jika tidak ada pemicu sampai horizon terakhir, pilih **4 weeks**. Catatan gambar: diperbarui ke SOP BIA 2026.

Bukti ini dapat menjadi dasar auto-suggestion di backend, tetapi exact boundary `= Rp4 miliar`, kebijakan override, dan konversi hari/minggu masih harus disahkan pemilik proses.

Gambar juga memuat financial risk bands: Very High `IDR 4 Billion`; High `≥ IDR 2 Billion – IDR 4 Billion`; Medium `≥ IDR 300 Million – IDR 2 Billion`; Low `≥ IDR 200 Million – IDR 300 Million`; Very Low `< IDR 200 Million`. Notasi batas atas pada gambar tidak menjelaskan semua kondisi sama-dengan; jangan mengubahnya diam-diam menjadi interval implementasi.

Regulatory: 3 breach laws/regulations, 2 non-compliance guidelines/requirements, 1 no foreseeable breach/non-compliance. Customer: 3 `>20%`, 2 `<20%`, 1 no customer affected. **Tepat 20% belum dijelaskan.** Persentase mengacu customer base business unit.

## D. IT dependency dan kategori fungsi

Part 2A: 30 blok fungsi, masing-masing empat baris layout mulai `10 + 4(n−1)`.

- C nama fungsi dan D Suggested MTD dipropagasi.
- E Expected MTD; petunjuk: **sama atau lebih singkat** daripada Suggested MTD.
- F kategori dari `VLOOKUP(E10,'BIA Category'!B3:C30,2,FALSE)` dan pola setara.
- G:N untuk aplikasi di master: aplikasi, RTO, RPO, workaround, backlog, DAAT, system usage, critical-gap explanation.
- O:V menyediakan pasangan field untuk aplikasi Others.
- H/I mengambil RTO/RPO dari `App. Systems` kolom E/F. Lookup mentah menjangkau sampai row 598; isi nyata master tidak sepanjang itu.
- Header DAAT: **Expected MTD − system RTO − backlog clearing time**. L/T input tidak berisi formula kalkulasi dalam workbook ini; komentar mengatakan dihitung di BIANCA.
- Header gap: wajib jika **RTO > MTD**, **tidak ada workaround**, dan **Full Dependency**.
- Note bawah: jika **RTO ≥ MTD**, jelaskan process workaround/justifikasi. Bedakan kondisi ini dari kondisi wajib critical gap.
- Backlog nol harus ditulis `0` menurut komentar, bukan kosong.

### Lookup kategori

| Expected MTD | Kategori dari sheet `BIA Category` |
|---|---|
| 1, 2, 3, 4 hours | Business Critical |
| 6, 8, 12, 13 hours; 1 day | Important |
| 2, 3 days; 1, 2, 3, 4 weeks | Others |

`image3.jpeg`: Business Critical `≤4h`; Important `>4h dan ≤24h`; Others `>24h`. Pilihan master diskret tidak sama dengan menerima semua durasi numerik. `NA` dan `SLA` ada pada master MTD tetapi tidak mempunyai mapping kategori; perilakunya OPEN.

RTO pada master aplikasi juga bisa berupa teks/range, misalnya `0-2 hrs`, `2-6 hrs`, atau NA. RPO berupa token LST/LSB/LDB dan lainnya. Tidak valid langsung melakukan pengurangan string atau menyamakan RPO dengan backlog time.

## E. Non-IT dependency

Part 2B: per fungsi, planned capacity D dan Expected MTD E; upstream F:K, downstream L:Q. Masing-masing memuat party/group, planned capacity, Expected MTD, SLA, outsourcing-service-provider flag, material-service flag.

Aturan petunjuk:

- capacity dependency lebih kecil dari fungsi, atau MTD dependency lebih panjang → jelaskan tindakan/workaround;
- upstream seharusnya capacity ≥ fungsi dan MTD ≤ fungsi;
- pihak eksternal memakai capacity `SLA` jika ada kesepakatan continuity, selain itu `NA`;
- tidak ada upstream/downstream ditandai NA.

Catatan bawah salah menyebut sebagian huruf kolom (misalnya G/L versus header aktual G/M). Gunakan **makna field** sebagai dasar validasi, lalu sepakati treatment downstream.

## F. Recovery strategy dan critical timing

Part 3: satu row per fungsi (`10`–`39`), field capacity, kategori, MTD, total staff, staff required, recovery level, prioritization strategy, outstanding-work strategy, recommended alternate-site strategy, seats tersedia/dibutuhkan, PC, fixed-line phone, fax, copier, resource lain, vital record dan lokasinya.

- Resource heading mengecualikan WFH dari alternate-site resource requirement.
- Vital record dan lokasi vital record **mandatory untuk Business Critical**.
- Komentar total staff meminta konsistensi dengan headcount/organization chart; aturan agregasi antar fungsi belum jelas karena staf dapat dipakai bersama.
- `image7.jpeg` memberi contoh **50% planned capacity tidak berarti 50% jumlah staf**. Jangan otomatis menghitung kebutuhan staff = capacity × headcount.
- `image6.jpeg`: rekomendasi Business Critical = Dedicated BCP Site/Split Operations; Important = Reciprocal BCP Site; Others = WFH/place with network. Master strategi juga berisi Hyspace.

Part 4 (`8`–`37`): deskripsi critical function, frekuensi, critical timing/deadline, aktivitas yang dilakukan. Master frekuensi berisi `Quartly` dan `Quarterly`, juga istilah ambigu seperti `BiMonthly`, `Biannually`.

## G. Anomali yang harus masuk acceptance/import/report design

| ID | Bukti | Dampak/tindak lanjut |
|---|---|---|
| XLS-01 | Versi filename/judul/drawing berbeda | Template ID/hash dan policy version terpisah; konfirmasi label output |
| XLS-02 | Ringkasan Sign Off 10 fungsi, bagian lain 30 | Jangan hilangkan fungsi 11–30 pada report |
| XLS-03 | Formula fungsi 25 memeriksa `BF_Criticality_26` tetapi mengeluarkan `BF_Criticality_25` | Terlihat di Part 3 E34, Part 4 C32, Appendix F31; jangan salin bug ke domain |
| XLS-04 | Named range `AppTable`, `IT_Application_Systems`, `Total_Seats_Required` dan lainnya `#REF!` | Mapping harus eksplisit; validasi setiap penggunaan |
| XLS-05 | `Process20` scope lokal RA Questionnaire merujuk external `#REF!` | Scope name harus diperhatikan saat resolve |
| XLS-06 | `BCM_CoordAlt` menunjuk D25 yang labelnya NIK alternate; label nama ada row 24 | Petakan berdasarkan makna dan isi contoh terisi sebelum import |
| XLS-07 | MTD master: `2 day` versus validation `2 days`; urutan 3h sebelum 2h | Pakai canonical code/duration, bukan string sort |
| XLS-08 | Gambar/reference lebih lengkap daripada validation sel | Simpan guide dan kalkulasi eksplisit, jangan hanya menyalin dropdown |
| XLS-09 | Day/week, RTO range, NA/SLA belum punya normalisasi definitif | Konversi dan null/sentinel harus disepakati |
| XLS-10 | External link ke workbook lain; references ke Introduction/BIA Assumption/Explanatory Notes hanya di cache eksternal | Nama sheet eksternal bukan bukti dokumen tersebut tersedia lokal |
| XLS-11 | Metadata dimension beberapa sheet tidak mencakup seluruh sel aktual | Import harus baca sel nyata, tidak hanya mengandalkan used-range metadata |
| XLS-12 | DB_Apps punya heading aplikasi tetapi proyeksi formula terisi terutama identitas fungsi/MTD/kategori | Hidden DB_* bukan desain relational DB siap pakai |

## Konsekuensi development

Workbook ini acuan proses, bukan executable specification tanpa ambiguitas. Pertahankan aslinya; koreksi export/mapping harus tercatat dan disetujui. Sebelum kalkulator final: minta contoh terisi yang sudah disetujui BCM, khususnya threshold boundaries, NA/SLA, RTO range, >10 fungsi, dan gap dependency.
