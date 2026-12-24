# IDX Riset

[English](README.md) | Bahasa Indonesia

Dashboard untuk riset saham Bursa Efek Indonesia. Menampilkan nilai IHSG, LQ45, IDX30, Kompas100,
JII, dan ISSI, daftar saham LQ45, IDX30, Kompas100, dan JII, harga (tertunda), grafik, indikator teknikal, dan asisten yang menjawab pertanyaan dari data tersebut.

Bukan broker dan bukan saran investasi.

## Cara pasang

Butuh [uv](https://docs.astral.sh/uv/getting-started/installation/) dan Python 3.12.

```bash
uv sync
cp .env.example .env
```

Asisten butuh API key. Isi `IDX_AGENT_LLM_API_KEY` di `.env` dengan key dari
[openrouter.ai](https://openrouter.ai). Tanpa key, hapus baris itu
dari `.env` (jangan dikosongkan); dashboard tetap jalan tanpa chat.

## Cara menjalankan

```bash
uv run idx-research-agent web                  # http://localhost:8000
uv run idx-research-agent prices BBCA TLKM     # harga harian
uv run idx-research-agent analyze BBCA         # statistik dan indikator
uv run idx-research-agent ask "Bagaimana tren BBCA 3 bulan terakhir?"
uv run idx-research-agent ask "..." --save       # simpan jawaban dan sumbernya di Firestore
uv run idx-research-agent ingest --years 10
uv run idx-research-agent eval search            # ukur pencarian dokumen, tanpa API key
uv run idx-research-agent eval assistant         # ukur asisten, memakai kuota API
uv run idx-research-agent record                 # rekam jawaban untuk versi publik, memakai kuota API
```

`ingest` mengunduh harga harian 10 tahun untuk 100 saham dari keempat daftar indeks ke
`data/cache/` (Parquet) dan, kalau diatur, ke Firestore. Boleh dijalankan berulang: semua tahun
ditulis ulang dari satu permintaan, dan data yang kehilangan lebih dari 5 sesi ditolak (kecuali
`--force`).

Dengan Firestore, `ingest` juga menyimpan nilai enam indeks dan angka laporan keuangan tiap saham
dari Yahoo: pendapatan, laba bersih, aset, liabilitas, ekuitas, dan jumlah saham, tahunan dan
kuartalan. Yahoo hanya memberi sekitar 4 tahun dan 5 kuartal terakhir; periode lama yang sudah
tersimpan tidak dihapus. Mata uang disimpan per laporan, karena sebagian emiten (misalnya ADRO dan
ITMG) melapor dalam USD.

### Firestore (opsional, paket Spark gratis)

1. Buat project di [console.firebase.google.com](https://console.firebase.google.com), tanpa
   billing. Buat database Firestore edisi **Standard**, id `(default)`, **production mode**
   (akses dari browser tertutup).
2. Project settings > Service accounts > Generate new private key. Simpan di folder `secrets/`
   (tidak masuk Git), lalu `chmod 600`.
3. Di `.env`: `IDX_AGENT_FIRESTORE_CREDENTIALS=secrets/nama-file.json`
4. Jalankan `ingest`. Tanpa pengaturan ini tidak ada data yang dikirim ke cloud.

Pengukuran pada 110.184 baris harga LQ45 (1 Desember 2026; jumlah baca/tulis dihitung dengan
penyimpanan tiruan di memori, belum di project Firestore sungguhan):

| Langkah | Baca | Tulis |
|---|---:|---:|
| `ingest` pertama | 45 | 501 |
| `ingest` kedua | 45 | 501 |

Ukuran 501 dokumen 16,8 MB sebelum indeks (kuota gratis: 1 GiB, 50.000 baca dan 20.000 tulis per
hari); dokumen terbesar 40 KB (batas 1 MiB).

Dokumen keterbukaan informasi diunduh manual dan disimpan per kode saham, misalnya
`data/disclosures/BBCA/rups.pdf`.

## Versi publik

`Dockerfile` menjalankan server dengan `IDX_AGENT_PUBLIC=true`, yang aman dibuka siapa saja:

- Semua saham IDX bisa dibuka. Saham di luar keempat daftar indeks dibatasi 20 pencarian per
  menit untuk semua pengunjung, supaya Yahoo tidak memblokir server.
- Asisten menampilkan jawaban asli dari model yang sudah direkam (`record`), lengkap dengan waktu
  dan nama modelnya. Model tidak pernah dipanggil, jadi server tidak butuh API key.
- Image hanya berisi `src/` dan dependency (`.dockerignore`), tanpa `.env`, `secrets/`, atau `data/`.

```bash
docker build -t idx-riset .
docker run --rm -p 8000:8000 idx-riset        # http://localhost:8000
```

Untuk Render, `render.yaml` sudah berisi pengaturan paket gratis: New > Blueprint, lalu pilih repo ini.
Setiap kali rekaman diperbarui, baca semua jawabannya sebelum commit.

| Diukur di laptop dengan batas 10% CPU dan 512 MB (2 Desember 2026) | Hasil |
|---|---:|
| Server siap (`/healthz`) | 30 detik |
| Halaman pertama, mengambil 45 saham LQ45 dari Yahoo | 19 detik |
| Pertama kali membuka Kompas100 setelah itu | 11 detik |
| Halaman berikutnya | 0,4 sampai 1,2 detik |
| Memori tertinggi | 142 MB |

Paket gratis tidur setelah 15 menit tanpa pengunjung, jadi dua baris pertama terulang saat bangun.

## Evaluasi

Mengukur mutu dengan data sintetis (harga dan dokumen buatan), jadi hasilnya bisa diulang dan
angka yang diingat model ketahuan salah. Jawaban yang benar dihitung kode, bukan model lain.

- **`eval search`**: 20 pertanyaan. Seberapa sering bagian dokumen yang benar ditemukan.
- **`eval assistant`**: 30 pertanyaan ke model di `.env`. Memeriksa tool yang dipakai, angka, urutan
  saham, angka tanpa sumber, penolakan (saran, prediksi), kutipan, waktu, dan token. Laporan di
  `reports/eval/`. Mulai dari sedikit: `eval assistant --only rsi live-price no-advice`.

| Pencarian dokumen (1 Desember 2026) | Recall@1 | Recall@5 |
|---|---:|---:|
| Memakai kata yang sama dengan dokumen | 10 dari 10 | 10 dari 10 |
| Memakai kata lain (misalnya "buyback") | 1 dari 10 | 2 dari 10 |

Asisten: 25 dari 30 pertanyaan lulus (gemini-3.5-flash-lite, sekali jalan, 1 Desember 2026). Ini angka
kelulusan pada data sintetis, bukan akurasi. Dari 5 yang gagal, 2 ternyata kesalahan pemeriksa.
Tool indeks berubah setelah pengukuran ini dan belum diukur ulang.

## Tes

`tests/` tidak ada di repo ini, jadi perintah `pytest` hanya untuk salinan lokal. CI menjalankan ruff,
mypy, dan membangun serta menyalakan image.

```bash
uv run pytest              # offline
uv run pytest -m live      # butuh internet dan API key
FIRESTORE_EMULATOR_HOST=localhost:8080 uv run pytest -m emulator   # butuh emulator Firestore
uv run ruff check .
uv run ruff format --check .
uv run mypy
```

## Struktur

Folder di bawah hanya memakai folder di atasnya: `data` <- `analysis` <- `assistant` <- `web`.
Satu permintaan halaman: `web/app.py` -> `data/feed.py` (harga dari `data/yahoo.py`) ->
`analysis/` -> `web/templates/`. Satu pertanyaan ke asisten: `assistant/agent.py` ->
`assistant/llm.py` dan tool di `assistant/stock_tools.py` / `assistant/index_tools.py`.

```text
src/idx_research_agent/
  models.py              bentuk data: riwayat harga, kutipan, nilai indeks
  market.py              jam bursa
  insights.py            format angka dan tanggal, kalimat penjelasan
  config.py              pengaturan dan log
  cli.py                 perintah idx-research-agent
  data/
    yahoo.py             harga, kutipan, nilai indeks, dan laporan keuangan dari Yahoo
    feed.py              salinan di memori, berapa lama berlaku, batas permintaan
    indices.py           anggota LQ45, IDX30, Kompas100, JII
  analysis/
    metrics.py           return, SMA, RSI, MACD, volume, saringan
    quality.py           cek kualitas data
    overview.py          harga yang ditampilkan, status bursa, daftar saham, statistik
    glossary.py          definisi dan rumus setiap metrik
  assistant/
    agent.py             prompt, percakapan, cek jawaban
    llm.py               koneksi ke model
    stock_tools.py       tool satu saham, dan bentuk hasil tool
    index_tools.py       tool indeks, saringan, perbandingan
    disclosures.py       pencarian dokumen dan kutipan
    recorded.py          jawaban yang direkam untuk versi publik
  web/
    app.py               alamat halaman dan API
    templates/           index.html, sections.html (bagian yang diperbarui), glossary.html
    static/              grafik, chat, pembaruan otomatis
  storage/
    ingest.py            harga 10 tahun, salinan lokal Parquet, nilai indeks, laporan keuangan
    store.py             dokumen harga, laporan keuangan, dan jawaban
    firestore.py         sambungan ke Firestore
  evaluation/            cases.py (pertanyaan), market.py (pasar sintetis), run.py (jalankan dan
                         periksa), report.py (laporan)
Dockerfile, render.yaml, .github/workflows/ci.yml
```

## Batasan

- Harga dari Yahoo Finance (endpoint tidak resmi), tertunda sekitar 10 menit, hanya untuk riset
  pribadi. Kalau dipakai umum, perlu sumber data berlisensi.
- Belum ada login. Perintah `web` hanya untuk `127.0.0.1`; server yang dibuka untuk umum harus memakai
  `IDX_AGENT_PUBLIC=true`.
- Indikator hanya memakai sesi yang sudah selesai (setelah 16:30 WIB).
- Daftar LQ45, IDX30, dan Kompas100 di `indices.py` berlaku sampai 29 Januari 2027, JII sampai 31 Mei
  2027. Semua disalin manual dari berita, bukan dari pengumuman resmi BEI.
  Tabel IDX30 di Kontan (2 November 2026) masih memuat PGEO dan tidak memuat DEWA, berlawanan
  dengan teks beritanya sendiri; daftar di sini mengikuti teksnya.
- IHSG dan ISSI hanya menampilkan nilai indeks, tanpa daftar saham.
- Libur bursa belum dimodelkan.
- Angka laporan keuangan dari Yahoo (endpoint tidak resmi) sudah disimpan, tetapi belum dipakai
  asisten atau halaman. Rasio fundamental belum ada.
- Angka di hasil tool dihitung kode, tapi kalimat jawaban asisten ditulis model dan belum dicek
  semuanya. Angka yang salah atau saran beli bisa lolos tanpa peringatan.
- Kutipan dokumen hanya dicek kalau ada hasil pencarian, pakai kutip ganda, dan minimal 20 karakter.
- Pertanyaan, hasil tool, dan potongan dokumen dikirim ke penyedia model.
