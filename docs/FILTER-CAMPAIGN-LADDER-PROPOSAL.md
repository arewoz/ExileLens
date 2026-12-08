# Propozycja: drabinka surowości w kampanii dla białych i niebieskich przedmiotów

Status: **ZATWIERDZONE 2026-12-08 (wariant A, stany z §4 bez zmian), wdrożone** na gałęzi `feature/filter-campaign-ladder`. Opis wdrożenia jest w §9.
Baza: `origin/main` f20c9e6. Dane: rejestr natywnych baz `NATIVE-GROUND-BASES-1` (PoB 0.24.0, commit 473b801).

## 1. Problem

Na Very Strict i Uber Strict filtr podczas levelowania pokazuje każdy biały (Normal) i niebieski (Magic) sprzęt.

To nie jest błąd. Tak brzmi zatwierdzona reguła z matrycy „approved 2026-10-12” (`profile_matrix.json` → `context.campaign`):

> AreaLevel <= 64: every level behaves like Relaxed for equipment … no equipment Hide rule applies

W kodzie ta reguła wygląda tak:

- `profile_policy.campaign_state(row)` zwraca zawsze kolumnę Relaxed.
- `ProfilePolicy.contexts` i `rules._derived_contexts` emitują parę reguł `[campaign]` (`AreaLevel <= 64`) i `[maps]` (`AreaLevel >= 65`).
- Bloki `Generic_NM_Top` (priorytet 600) i `Generic_NM_Low` (601), razem z wariantami `*_BuildIrrelevant`, dostają w kampanii stan z kolumny Relaxed:

| Wiersz | Stan w kampanii (każdy poziom) |
|---|---|
| `eq_normal_low` / `eq_magic_low` | QUIET |
| `eq_normal_top` / `eq_magic_top` | SHOW |

Wybór poziomu surowości działa więc tylko na mapach. W kampanii wszystkie pięć poziomów daje ten sam wynik dla białego i niebieskiego sprzętu.

## 2. Dane: drop level baz

Każda naziemna baza w rejestrze ma `drop_level`, czyli DropLevel gry z PoE2DB. W zbiorach generatora (`rules.generic_sets()`) brakuje go dla 0 baz.

Nie używam `base_tiers.json`: 713 z 783 nazw jest tam nieznanych rejestrowi.

Grupy drop levelu wyznaczyłem z naturalnych skupisk wartości:

| drop level | `low_eq` (bazy) | w tym buty | `top_eq` | ~rozmiar listy |
|---|---|---|---|---|
| 1–8 | 115 | 12 | 2 | 2,2 KB |
| 10–16 | 138 | 19 | 1 | 2,8 KB |
| 20–28 | 91 | 6 | 1 | 1,8 KB |
| 33–40 | 259 | 31 | 0 | 6,4 KB |
| 43–50 | 170 | 18 | 0 | 3,4 KB |
| 51–56 | 220 | 20 | 41 | 4,9 KB |
| 57–63 | 107 | 11 | 12 | 2,4 KB |
| 65+ | 116 | 22 | 355 | 2,6 KB |

Wniosek: w kampanii prawie cały biały i niebieski sprzęt to `low_eq`. Bazy `top_eq` zaczynają wypadać dopiero od drop levelu 51. Wyjątki to cztery różdżki i laski: Ashen Staff, Voltaic Staff, Siphoning Wand i Galvanic Wand. Drabinka dla kampanii musi więc rozróżniać bazy `low_eq` po drop levelu, bo podział top/low niewiele tu daje.

## 3. Pojęcia

- **Próg wczesnej kampanii (floor).** Do `AreaLevel <= F` każdy poziom działa jak dziś (kolumna Relaxed). Proponuję **F = 15**. Wtedy wszystkie dropy pochodzą z baz o drop levelu ≤ 16, gracz wymienia sprzęt co strefę i nie ma jeszcze waluty na crafting. Do wartości 15 i tak żaden próg „przestarzałej bazy” z tabeli niżej by nie zadziałał.
- **Baza przestarzała.** `drop_level < AreaLevel − GAP`. Gap zależy od poziomu surowości. Język filtra nie umie porównać wartości przedmiotu z wartością obszaru, dlatego warunek odwracamy. Każda grupa drop levelu dostaje własny próg obszaru `AreaLevel >= (max drop level grupy) + GAP`. To ten sam pomysł co `WAYSTONE_BANDS`, z tym że liczymy od najwyższego drop levelu grupy, więc żadna baza nie zostanie uznana za przestarzałą za wcześnie.
- **Baza bieżąca.** Baza `low_eq`, która nie jest przestarzała.

Progi ukrywania dla kampanii (`AreaLevel <= 64`):

| drop level | GAP 15 | GAP 10 |
|---|---|---|
| 1–8 | AL ≥ 23 | AL ≥ 18 |
| 10–16 | AL ≥ 31 | AL ≥ 26 |
| 20–28 | AL ≥ 43 | AL ≥ 38 |
| 33–40 | AL ≥ 55 | AL ≥ 50 |
| 43–50 | — (65, mapy) | AL ≥ 60 |
| 51+ | — | — |

## 4. Proponowana drabinka (tylko kampania, `F < AreaLevel <= 64`)

| Grupa w kampanii | Relaxed | Recommended | Strict | Very Strict | Uber Strict |
|---|---|---|---|---|---|
| Normal, baza bieżąca | QUIET | QUIET | QUIET | **HIDE** | **HIDE** |
| Normal, baza przestarzała | QUIET | QUIET ¹ | **HIDE** (GAP 15) | **HIDE** (GAP 10) | **HIDE** |
| Magic, baza bieżąca | QUIET | QUIET | QUIET | QUIET | **HIDE** ² |
| Magic, baza przestarzała | QUIET | QUIET | **HIDE** (GAP 15) | **HIDE** (GAP 10) | **HIDE** |
| Magic **buty** (każdy drop level) | QUIET | QUIET | QUIET | QUIET | QUIET ³ |
| `top_eq` (Normal/Magic) | SHOW | SHOW | SHOW | SHOW | **QUIET** |
| `build_relevant_base` (pas buildu) | bez zmian | bez zmian | bez zmian | bez zmian | bez zmian |

¹ Wariant do decyzji: Recommended ukrywa przestarzałe białe z GAP 15. Domyślnie proponuję zostawić Recommended bez zmian, bo to poziom domyślny dla nowych graczy.

² Na Uber Strict bez snapshotu buildu w kampanii od AL 16 do ~50 nie zostaje prawie żaden biały ani niebieski sprzęt. Zostają tylko buty Magic i nieliczne bazy `top_eq`. Taki jest sens „Uber”, ale trzeba to napisać w opisie poziomu.

³ Buty Magic zostają, bo filtr nie widzi movement speed (`HasExplicitMod` jest poprawnym warunkiem, ale nie jest emitowany). Bez tego wyjątku Very Strict i Uber ukrywałyby buty z prędkością ruchu, czyli najważniejszy niebieski przedmiot podczas levelowania. Gdy emisja `HasExplicitMod "of …"`/movement speed zostanie dodana, wyjątek można zawęzić.

Niezmienniki:

- Relaxed w kampanii pozostaje identyczny z dzisiejszym zachowaniem.
- Na każdej kolumnie widoczność jest monotoniczna: przejście w stronę surowszego poziomu nigdy nie podnosi widoczności.
- Do AL ≤ F wszystkie poziomy pokazują to samo co dziś.
- Rzadkie, unikaty, gemy, flaski, charmy, waluta i wszystkie wiersze z `protected_floor` są bez zmian.
- Modyfikator Build Intelligence (`build_modified`) nadal tylko obniża widoczność. Pas buildu (priorytety < 600) nadal ma pierwszeństwo przed regułami generycznymi.
- Mapy (`AreaLevel >= 65`): bez zmian.

## 5. Implementacja

### Wariant A (zalecany): grupy BaseType × próg AreaLevel, bez nowego warunku

- `profile_matrix.json` dostaje nową sekcję `campaign` obok `rows`. Sekcja zawiera `floor_area_level`, `outdated_gap` per poziom, wiersze `eq_nm_current_normal`, `eq_nm_current_magic`, `eq_nm_outdated_normal`, `eq_nm_outdated_magic`, `eq_nm_top`, wyjątek `magic_boots` oraz grupy drop levelu.
- `profile_policy` dostaje `campaign_state(row, level)` zamiast stałej kolumny Relaxed (dla tych wierszy) oraz funkcję progów grupy.
- `rules.py`, blok N/M (~L599–613), robi trzy rzeczy:
  1. dzieli `low_eq` na grupy drop levelu z rejestru;
  2. dla każdej grupy emituje regułę `Hide` z warunkami `AreaLevel >= próg` i `AreaLevel <= 64`. Takie podwójne warunki już się emituje dla waystone'ów, `rules.py` ~L406;
  3. dodaje regułę na floor `AreaLevel <= F`, a potem obecne reguły `[campaign]` w nowym stanie.
- Koszt: jeden plik filtra to jeden poziom. Dochodzi ≤ 6 grup × 2 rarity, czyli maksymalnie 12 reguł Hide, plus reguły floor. Rozmiar to około +20–25 KB list BaseType, bo każda baza pojawia się jeszcze raz w regule kampanii. Nie potrzeba nowego warunku, nowej osi `rule_ir` ani rozszerzenia oracle o warunek.
- Wyrocznia (`profile_oracle.rows_of` / `classify`) musi brać pod uwagę obszar: wiersz kampanii zależy od `item.area_level` i `drop_level` z rejestru.

### Wariant B: emisja `DropLevel`

- Każde pasmo obszaru dostaje regułę `DropLevel <= pasmo_lo − GAP`, bez list BaseType.
- Plusy: mały filtr. Obejmuje też nowe bazy, których rejestr nie zna.
- Koszt:
  - `DropLevel` trzeba dodać do `EMITTED_NUMERIC_CONDITIONS`;
  - trzeba dodać oś `NUMERIC`/`AXES` w `rule_ir`;
  - wyrocznia i podgląd (`PreviewItem`) muszą znać drop level;
  - trzeba sprawdzić w grze, że `DropLevel` działa na ziemi zgodnie z drop levelem z PoE2DB. To ręczny krok właściciela.

## 6. Wpływ na testy i dane zatwierdzone

Nie da się tego wdrożyć bez zmiany zatwierdzonej matrycy, czyli bez decyzji właściciela:

- `tests/fixtures/filter_profile_matrix_approved.json` oraz `test_the_shipped_matrix_is_the_approved_matrix` → nowa wersja z datą zatwierdzenia.
- `test_campaign_behaves_like_relaxed_at_every_level` i `test_campaign_hides_only_the_relaxed_column` (`tests/test_filter_profile_system_v2.py`) → do zastąpienia testami drabinki:
  - floor pokazuje wszystko;
  - przestarzała baza jest ukryta dokładnie od progu;
  - buty Magic nigdy nie są ukryte;
  - Relaxed jest bez zmian;
  - widoczność jest monotoniczna między poziomami.
- `context.campaign` w matrycy i docstring `profile_policy` / `rules.py` (linia 5) → nowy opis.
- `crafting_intel.py:308` używa `pp.campaign_state(row)` dla wierszy craftingowych. Wiersze craftingowe zostają przy Relaxed, więc sygnatura musi zostać zgodna wstecz.
- Akceptacja w grze (`MANUAL_CHECK.md`) to ręczny krok właściciela.

## 7. Ryzyka

- **Brak buildu i Uber Strict:** prawie pusta podłoga w środku kampanii (przypis ²).
- **Drop level ≠ przydatność:** niska baza z dobrymi modami (np. +poziom gemów na różdżce) zostanie ukryta jako Magic przestarzała. Łagodzą to pas buildu i GAP 15 na Strict.
- **Nieznane nowe bazy** (patch): w wariancie A nie trafiają do żadnej grupy, więc działa na nie dzisiejsze zachowanie (widoczne). To bezpieczna strona.
- **Rozmiar filtra:** +20–25 KB na plik. Do sprawdzenia przy limitach importu filtra.

## 8. Decyzje właściciela

1. Czy zatwierdzona matryca może się zmienić (nowa wersja „approved”)?
2. Stany per poziom: tabela z §4 bez zmian, czy z poprawkami? Szczególnie Recommended (¹) i Uber (²).
3. Floor F: 15 (proponowane), 10 czy 20?
4. GAP: Strict 15 / Very Strict i Uber 10 (proponowane), czy jeden GAP dla wszystkich?
5. Wariant implementacji: A (listy BaseType, bez nowego warunku; zalecany) czy B (emisja `DropLevel`)?
6. Wyjątek butów Magic: zostawić do czasu emisji movement speed (proponowane)?

## 9. Wdrożenie (wariant A)

- **Matryca:** nowa sekcja `campaign_ladder` w `src/exilelens/filters/data/profile_matrix.json` i w `tests/fixtures/filter_profile_matrix_approved.json`. Zawiera:
  - `floor_area_level` 15;
  - `outdated_gap` Strict 15, Very Strict 10, Uber Strict 10;
  - grupy drop levelu z §2;
  - sufity (`ceilings`).
  Wiersze `rows` są bez zmian.
- **Model sufitu:** w kampanii stan wiersza z drabinki to najmniej widoczny z dwóch stanów: kolumny Relaxed tego wiersza i sufitu dla bazy, rarity i obszaru. Sufit SHOW+ oznacza brak ograniczenia (Relaxed, Recommended i obszary do AL 15).
  - Drabinka obejmuje wiersze `eq_*_low`, `eq_*_top`, `build_irrelevant_generic_nm`, `craft_low` i `craft_unknown`.
  - `craft_low` i `craft_unknown` mają w kampanii zawsze stan ≤ wiersza generycznego. Przy remisie przegrywają z nim (priorytet 630/631 wobec 600/601), więc dla baz z drabinki nie emitują reguł kampanii. Te bazy rozstrzygają reguły `Generic_NM_*`.
  - Wiersze `craft_relevant` i `craft_premium` (z progiem ItemLevel) oraz pas buildu są poza drabinką.
- **Kod:**
  - `profile_policy`: `campaign_ladder`, `ladder_rows`, `outdated_threshold`, `campaign_ceiling`, `campaign_pieces`.
  - `rules`: `ladder_facts` (top / buty / drop level z rejestru) oraz `RuleGenerator._emit_nm`.
  - `profile_oracle.campaign_row_state`: wyrocznia liczy stan niezależnie od wygenerowanych reguł.
- **Emisja:**
  - Stany widoczne: rozłączne reguły na kombinację (rarity, przedział AreaLevel, stan).
  - Ukrywanie: jedna reguła Hide na wiersz. Gdy mapy też są HIDE, ta sama reguła ma warunek `AreaLevel >= próg` bez górnej granicy i obejmuje także mapy.
  - Reguły Hide stoją po wszystkich widocznych, więc ukrywają dokładnie fragmenty HIDE.
  - Relaxed i Recommended dają identyczny filtr jak na main.
- **Rozmiar filtra bez buildu, motyw Void Gold** (main → gałąź):

  | Poziom | Rozmiar | Reguły |
  |---|---|---|
  | Relaxed | 201 → 201 KB | 133 → 133 |
  | Recommended | 318 → 318 KB | 145 → 145 |
  | Strict | 355 → 351 KB | 188 → 197 |
  | Very Strict | 388 → 383 KB | 243 → 249 |
  | Uber Strict | 397 → 401 KB | 244 → 247 |
- **Testy** (`tests/test_filter_profile_system_v2.py`):
  - dwa stare testy kampanii zastąpiłem testami kontraktu drabinki;
  - Relaxed i Recommended oraz obszary do floor są bez zmian;
  - widoczność jest monotoniczna, a ukrywane jest tylko N/M z drabinki;
  - wyrocznia zgadza się z filtrem na 12 poziomach obszaru;
  - próg dla Rusted Cuirass wypada dokładnie na AL 23 / 18;
  - niebieskie buty nie są ukrywane;
  - build nie ukrywa w kampanii niczego, co filtr ogólny pokazuje.
- **Akceptacja w grze** (`MANUAL_CHECK.md`) to ręczny krok właściciela i nie została wykonana.
