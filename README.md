# Photo Archive — Fabryka Skanowania Zdjęć

Lekka, ultraszybka taśma produkcyjna do masowego skanowania starych zdjęć rodzinnych na płaskim skanerze SANE (**Epson Perfection V39II** + czarny brystol pod pokrywą):

- **Zero klikania:** `Spacja` = skan awersu (`600 DPI`), `R` = skan rewersu (`300 DPI`) + automatyczne parowanie z awersem + sygnał dźwiękowy *ding* po zakończeniu.
- **Działa w sieci LAN:** sterujesz z laptopa (`http://localhost:8080`) albo telefonu/tabletu położonego przy albumie.
- **Maksymalna jakość JPG:** przechwytywanie bezstratne przez `scanimage --format=tiff`, bezpośrednie wycinanie z bufora RGB z interpolacją Lanczos4 i zapis jako **JPG 4:4:4 (`subsampling=0`, jakość 98%)** bez podwójnej kompresji.
- **Niezmienne ID i kontekst wsadów:** `data/batches/B001_<nazwa>/{batch.yaml,01_raw_sheets/,02_photos/}` + `data/factory.db` (SQLite) — gotowa baza pod etap AI (OCR rewersów, lokalizacje, datowanie, grupowanie wydarzeń, `.xmp`).

## Uruchomienie

```bash
uv venv --python 3.12 .venv
uv pip install --python .venv/bin/python -e .
.venv/bin/photo-archive
```

## Licencja i uznanie autorstwa

MIT License. Moduły detekcji prostokątów (`detector.py`) i interfejsu SANE (`scanner.py`) zostały zaadaptowane z projektu [`zhitko/immich-scanner`](https://github.com/zhitko/immich-scanner) (Copyright (c) 2026 Vladimir, MIT License).
