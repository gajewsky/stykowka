# Stykówka — Ciemnia Skanowania Zdjęć

Lekka, ultraszybka taśma produkcyjna do masowego skanowania starych zdjęć rodzinnych na płaskim skanerze SANE (**Epson Perfection V39II** + czarny brystol pod pokrywą):

- **Rytm taśmy:** `Spacja` = skan awersu (`600 DPI`), `R` = skan rewersu (`300 DPI`) + automatyczne parowanie z awersem + sygnał dźwiękowy *ding*.
- **Działa w sieci LAN:** sterujesz z laptopa (`http://localhost:8080`) albo z telefonu/tabletu położonego przy albumie.
- **Maksymalna jakość JPG:** przechwytywanie bezstratne przez `scanimage --format=tiff`, bezpośrednie wycinanie i prostowanie Lanczos4 prosto z bufora RGB i zapis jako **JPG 4:4:4 (`subsampling=0`, jakość 98%)** bez podwójnej kompresji.
- **Stół podświetlany (Analog Lightbox):** szybki podgląd wyciętych kadrów, pełnoekranowa lupka, obrót 90° pojedynczo lub dla całego arkusza jednym kliknięciem oraz interaktywny edytor ramek na Canvasie.
- **Gotowe pod AI:** niezmienne ID (`B001_S001_P01.jpg`), kontekst wsadów w `batch.yaml`, sparowane rewersy `*_back.jpg` i baza SQLite `data/factory.db`.

## Uruchomienie

```bash
cd ~/Projects/stykowka
uv venv --python 3.12 .venv
uv pip install --python .venv/bin/python -e .
.venv/bin/stykowka
```

## Licencja i uznanie autorstwa

MIT License. Moduły detekcji prostokątów (`detector.py`) i interfejsu SANE (`scanner.py`) zostały zaadaptowane z projektu [`zhitko/immich-scanner`](https://github.com/zhitko/immich-scanner) (Copyright (c) 2026 Vladimir, MIT License).
