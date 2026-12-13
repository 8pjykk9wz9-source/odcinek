# NaLimicie – strona i baza odcinków

Strona wsparcia i polityka prywatności aplikacji **NaLimicie** (iOS) oraz automat, który co noc buduje
bazę odcinkowych pomiarów prędkości (OPP) z OpenStreetMap i publikuje ją jako `sections.json`
na GitHub Pages.

- `docs/` – strona (index.html, privacy.html)
- `tools/build_sections/build_sections.py` – generator bazy (Overpass API → sections.json)
- `.github/workflows/sections.yml` – nocna aktualizacja i publikacja

## Licencje

- **Baza odcinków (`sections.json`)** powstaje z danych OpenStreetMap i jest udostępniana na licencji
  [Open Database License (ODbL) 1.0](https://opendatacommons.org/licenses/odbl/1-0/).
  © [współtwórcy OpenStreetMap](https://www.openstreetmap.org/copyright).
  Możesz ją kopiować i przetwarzać na tych samych warunkach (uznanie źródła, udostępnianie na tej samej licencji).
- Aktualna baza: https://8pjykk9wz9-source.github.io/odcinek/sections.json
