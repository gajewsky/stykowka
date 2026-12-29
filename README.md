# Stykówka — Darkroom Photo Scanning Station

High-throughput flatbed scanning station for digitizing thousands of analog family prints (color and B&W) with a SANE scanner (tested with **Epson Perfection V39II** + black matte bristol backdrop):

- **Production-line rhythm:** `Space` scans fronts (`600 DPI`), `R` scans backs (`300 DPI`) with automatic front/back pairing, plus an optional WebAudio completion chime.
- **Analog Lightbox Web UI:** runs over LAN (laptop, tablet, or phone next to the scanner) with instant straightened thumbnails, 1-click batch 90° rotation, full-screen loupe, and an interactive rotated-box crop editor.
- **Zero double-JPEG loss:** captures uncompressed TIFF via `scanimage`, crops and deskews with Lanczos4 directly from the in-memory RGB buffer, and exports full-chroma **JPG 4:4:4 (`subsampling=0`, quality 98%)**.
- **AI-ready archive layout:** immutable photo IDs (`B001_S001_P01.jpg`), batch metadata (`batch.yaml` with description, era, locations, and people list), paired backs (`*_back.jpg`), and SQLite (`factory.db`).

## Quick Start (Docker)

```bash
cp .env.example .env
mkdir -p data
docker compose up -d --build
```

The Docker image bundles `sane-utils` and the official Epson Scan 2 SANE backend + non-free plugin/firmware (`INSTALL_EPSONSCAN2=1` by default). USB hot-plugging is supported via `/dev/bus/usb` and `/run/udev`.

## Local Development

```bash
uv venv --python 3.12 .venv
uv pip install --python .venv/bin/python -e .
.venv/bin/stykowka
```

## License & Attribution

MIT License. The multi-photo flatbed detector (`detector.py`) and SANE driver wrapper (`scanner.py`) are adapted from [`zhitko/immich-scanner`](https://github.com/zhitko/immich-scanner) (Copyright (c) 2026 Vladimir, MIT License).
