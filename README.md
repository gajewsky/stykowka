<p align="center">
  <img src="docs/logo.svg" alt="Stykówka logo" width="120" height="120" />
</p>

<h1 align="center">Stykówka</h1>

<p align="center">
  <strong>High-throughput darkroom flatbed scanning station for analog photo prints.</strong><br/>
  Place 3–4 prints on a black matte bristol backdrop, press <kbd>Space</kbd>, and get straightened, auto-oriented 600 DPI JPG 4:4:4 archives with physical print dimensions embedded in EXIF/XMP.
</p>

<p align="center">
  <img src="https://img.shields.io/badge/Python-3.12%2B-3776AB?style=flat-square&logo=python&logoColor=white" alt="Python 3.12+" />
  <img src="https://img.shields.io/badge/Docker-SANE%20%2B%20Epson%20Scan%202-2496ED?style=flat-square&logo=docker&logoColor=white" alt="Docker" />
  <img src="https://img.shields.io/badge/Output-JPG%204%3A4%3A4%20Q98-e29537?style=flat-square" alt="JPG 4:4:4 Q98" />
  <img src="https://img.shields.io/badge/License-MIT-59b37a?style=flat-square" alt="MIT License" />
</p>

<p align="center">
  <img src="docs/screenshot.png" alt="Stykówka Analog Lightbox Web UI" width="100%" />
</p>

---

## Highlights

- **Production-line rhythm:** press <kbd>Space</kbd> to scan fronts (`600 DPI`) or <kbd>R</kbd> to scan backs (`300 DPI`) with automatic front/back pairing, plus a 3-tier WebAudio completion chime (`ok` / `warn` / `error`).
- **Phone Remote (`/remote`):** open the built-in QR code on your phone next to the scanner for one-tap front/back capture, haptic feedback, screen Wake Lock, and instant tap-to-rotate review.
- **Zero double-JPEG loss:** captures uncompressed PNM via `scanimage` (SANE), detects and deskews each print with Lanczos4 directly from the in-memory RGB buffer, and exports full-chroma **JPG 4:4:4 (`subsampling=0`, quality 98%)**.
- **Black-bristol multi-print detector:** segments up to 4–6 prints per flatbed sheet using 3D RGB + MAD + local-texture backdrop modeling, with an interactive rotated-box crop editor (<kbd>E</kbd>) and a live per-sheet **Keep borders / Trim edges** toggle (~0.4 mm paper-bevel inset).
- **Offline ONNX auto-orientation:** automatically rotates upright prints (`0° / 90° / 180° / 270°`) locally on CPU (~100 ms/photo, ~98.8% accuracy) with 1-click batch rotation fallback.
- **Physical print dimensions in EXIF & XMP:** computes true upright print size in millimeters (`px / dpi × 25.4`), matches classic analog formats (`9×13 cm`, `10×15 cm`, `6×9 cm`, `6×6 cm`, `Polaroid`, etc.), and losslessly embeds DPI + `stykowka:*` metadata without touching `ImageDescription`.
- **Clean archive layout:** immutable photo IDs (`B001_S001_P01.jpg`), paired backs (`*_back.jpg`), structured `batch.yaml` context (era, locations, people, notes), and SQLite (`factory.db`) ready for downstream indexing or AI tagging.

## Quick Start (Docker)

```bash
cp .env.example .env
mkdir -p data
docker compose up -d --build
```

Then open `http://localhost:8080` (or `http://localhost:8080/remote` on your phone).

The Docker image bundles `sane-utils`, the offline ONNX orientation model, and the official Epson Scan 2 SANE backend + plugin (`INSTALL_EPSONSCAN2=1` by default, tested with **Epson Perfection V39II**). USB hot-plugging is handled via `/dev/bus/usb` and `/run/udev`. To store batches on an NFS/SMB share while keeping SQLite WAL on fast local SSD, point `STYKOWKA_DATA_DIR` to local storage and `STYKOWKA_BATCHES_DIR` to the network mount in `.env`.

## Local Development

```bash
uv venv --python 3.12 .venv
uv pip install --python .venv/bin/python -e .
.venv/bin/stykowka
```

## Archive Layout

```text
batches/
└── B001_summer_trip_1994/
    ├── batch.yaml               # Batch title, era, locations, people, notes
    ├── 01_raw_sheets/           # Full flatbed sheet scans (front + back)
    ├── 02_photos/               # Straightened 600 DPI JPG 4:4:4 prints + *_back.jpg
    └── 03_previews/             # Lightweight web thumbnails for the Lightbox UI
```

## Flatbed Layout Guide (A4 / Epson V39II)

For classic `9×13 cm` prints on an A4 flatbed (`216 × 297 mm`), a **2×2 portrait layout** with ~10 mm cross spacing fits cleanly without edge clipping:

<details>
<summary>View 1:1 flatbed placement diagram</summary>
<br/>
<img src="docs/v39ii-layout-guide.png" alt="A4 Flatbed 2x2 print placement guide" width="100%" />
</details>

## License & Attribution

MIT License. The multi-photo flatbed detector (`detector.py`) and SANE driver wrapper (`scanner.py`) were initially adapted from [`zhitko/immich-scanner`](https://github.com/zhitko/immich-scanner) (Copyright (c) 2026 Vladimir, MIT License). The bundled offline orientation model uses [`DuarteBarbosa/deep-image-orientation-detection`](https://huggingface.co/DuarteBarbosa/deep-image-orientation-detection) (MIT License).
