# IDX Riset

Dashboard untuk riset saham Bursa Efek Indonesia, fokus LQ45. Menampilkan harga (tertunda),
grafik, indikator teknikal, dan asisten yang menjawab pertanyaan dari data tersebut.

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
```

Dokumen keterbukaan informasi diunduh manual dan disimpan per kode saham, misalnya
`data/disclosures/BBCA/rups.pdf`.

## Tes

```bash
uv run pytest              # offline
uv run pytest -m live      # butuh internet dan API key
uv run ruff check .
uv run ruff format --check .
uv run mypy
```

## Struktur

```text
src/idx_research_agent/
  yahoo.py, feed.py        ambil harga, cache
  analytics/               return, SMA, RSI, MACD, rasio, saringan
  quality.py, glossary.py  cek kualitas data, definisi metrik
  agent.py, lq45_tools.py  asisten dan tool-nya
  llm.py                   koneksi ke model
  disclosures.py           pencarian dokumen dan kutipan
  web.py, templates/, static/
  cli.py
tests/
```

## Batasan

- Harga dari Yahoo Finance (endpoint tidak resmi), tertunda sekitar 10 menit, hanya untuk riset
  pribadi. Kalau dipakai umum, perlu sumber data berlisensi.
- Belum ada login. Server hanya untuk `127.0.0.1`.
- Indikator hanya memakai sesi yang sudah selesai (setelah 16:30 WIB).
- Daftar LQ45 di `lq45.py` disalin manual dan berlaku sampai 29 Januari 2027.
- Libur bursa belum dimodelkan.
- Rasio fundamental sudah ada fungsinya, tapi belum ada sumber laporan keuangan.
- Angka di hasil tool dihitung kode, tapi kalimat jawaban asisten ditulis model dan belum dicek
  semuanya. Angka yang salah atau saran beli bisa lolos tanpa peringatan.
- Kutipan dokumen hanya dicek kalau ada hasil pencarian, pakai kutip ganda, dan minimal 20 karakter.
- Pertanyaan, hasil tool, dan potongan dokumen dikirim ke penyedia model.
- Tool harga satu saham milik asisten belum memakai cache.
