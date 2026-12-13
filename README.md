# Odcinek – strona i baza odcinków

Strona wsparcia i polityka prywatności aplikacji **Odcinek** (iOS) oraz automat, który co noc buduje
bazę odcinkowych pomiarów prędkości (OPP) z OpenStreetMap i publikuje ją jako `sections.json`
na GitHub Pages.

- `docs/` – strona (index.html, privacy.html)
- `tools/build_sections/build_sections.py` – generator bazy (Overpass API → sections.json)
- `.github/workflows/sections.yml` – nocna aktualizacja i publikacja

Dane odcinków: © współtwórcy OpenStreetMap, licencja ODbL.
