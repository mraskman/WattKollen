# WattKollen — Del 1–4

WattKollen är ett lokalt verktyg för att följa spotpris och uppskatta effekt, energi och rörliga elkostnader för apparater i vardagsrummet. Projektet innehåller datamodeller, kalkylmotor, pris-API med lokal cache, scenarier och ett Streamlit-gränssnitt.

## Kom igång

Python 3.11 eller senare rekommenderas.

```bash
python -m venv .venv
source .venv/bin/activate  # Windows: .venv\\Scripts\\activate
python -m pip install -e ".[dev]"
streamlit run app.py
```

Kör testerna med:

```bash
pytest -v
```

Appen startas från projektroten. Den läser `data/settings.json` (eller använder `data/settings.example.json` om den lokala filen saknas), `data/devices.json` och sparar prisdata i `data/price_cache/`.

## Funktioner

- **Del 1 – Grund:** JSON-data, typade datamodeller, validering och ren kalkylmotor.
- **Del 2 – Elpriser:** Hämtning av spotpriser från elprisetjustnu.se, cache per dag/elområde och offline-fallback.
- **Del 3 – Scenarier:** Standardlägen, avstängda och aktiverade apparater, egna scheman och jämförelser av rörlig årskostnad.
- **Del 4 – Gränssnitt:** Tre Streamlit-flikar för vardagsrummets drift, elpriser/besparingar och avtalsinställningar.

## Data och enheter

- Effekt anges i watt (W), energi i kilowattimmar (kWh) och rörliga kostnader i kr/kWh.
- Spotpris, påslag, nätavgifter och energiskatt hanteras exklusive moms i beräkningslagret.
- Moms appliceras en gång i kalkylmotorns funktion för slutligt pris inklusive moms.
- Fasta avgifter redovisas separat och räknas aldrig in i apparatscenariernas besparingar.
- Dygnsscheman måste summera till 24 timmar (tolerans 1e-6). Årsenergi använder 261 vardagar + 104 helgdagar = 365 dagar.
- Appens fasta elprisfält lagras som det valfria JSON-fältet `fast_elpris_kr_per_kwh_exkl`; det behövs eftersom grundinställningarna inte innehåller ett avtalspris för fast avtal.

## Scenarier

`wattkollen.scenarios` innehåller fyra förvalda scenarier: Nuläge, Sonos surround + Sub urkopplade, Semesterläge och Julmys. En apparat med `inkopplad: false` kan aktiveras genom `aktiverade_ids`. `avaktiverade_ids` kopplar bort en apparat helt och har företräde vid motstridiga val.

Besparingar beräknas endast på energi × rörligt totalpris inklusive moms. Fasta abonnemangsavgifter påverkar inte besparingen.

## Elpriser och cache

Spotpriser hämtas från `elprisetjustnu.se` och behandlas som kr/kWh exklusive moms. Cachefiler skrivs till `data/price_cache/YYYY-MM-DD_SE4.json`. Vid avbrott kan den senast daterade cachefilen för samma elområde användas som reserv för dagens eller passerade datum. Reservpriser markeras i gränssnittet.

## Viktiga begränsningar

- Effektvärden märkta `uppskattning` är preliminära och bör ersättas med mätvärden när möjligt.
- Avtalstypen `fast` kräver att användaren anger avtalat fast elpris i gränssnittets inställningar. Utan det värdet går det inte att beräkna avtalskostnaden korrekt.
- Pris- och kostnadsresultat är uppskattningar utifrån registrerade effekter, schema och tariffuppgifter. De ersätter inte elmätarens eller elleverantörens faktiska debiteringsunderlag.

## Filer och sekretess

`data/settings.json` och `data/price_cache/` ignoreras av Git. `settings.example.json` och `devices.json` är spårbara projektdata.

starta med 

cd ~/Hämtningar/WattKollen
.venv/bin/pytest -v
.venv/bin/streamlit run app.py

Lokalt

cd ~/Hämtningar/WattKollen && .venv/bin/streamlit run app.py

