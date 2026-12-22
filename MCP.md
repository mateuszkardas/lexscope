# Serwer MCP (D04)

Serwer działa tylko przez stdio i tylko czyta. Uruchamia go `lexscope.py mcp` (README). Narzędzia i wspólne konwencje są w `tools/mcp_tools.py`, typy identyfikatorów w `tools/ids.py`, nowe odczyty wspólne z CLI w `tools/records.py`. Każde narzędzie korzysta z tych samych funkcji co CLI i WWW (`tools/explorer.py`).

```sh
P=.venv/bin/python
$P lexscope.py --target "$D" mcp     # instalacja: aktywne wydanie z $D/releases/ACTIVE przy starcie
$P lexscope.py --release "$R" --model "$M" mcp --judgments "$J" --sources "$SRC"
$P lexscope.py mcp            # bez wydania: tylko search_law i get_article na próbce
```

Od beta.2 wpis klienta wskazuje **target instalacji**, a nie folder wydania. Ma postać `command`: Python z `.venv`, `args`: `[".../lexscope.py", "--target", D, "mcp"]`. Serwer rozwiązuje `D/releases/ACTIVE` i aktywną warstwę synchronizacji `D/sync/ACTIVE` przy każdym starcie, a wybór semantyczny bierze z ustawień instalacji. Po aktualizacji danych i po synchronizacji wpis zostaje bez zmian. Po nowej wersji kodu (nowy katalog `lexscope-WERSJA`) trzeba go zapisać ponownie przez `mcp-config KLIENT --target D --write`. Robi to `lexscope.py update`. Stary wpis z `--release` (beta.1) zostaje wtedy zamieniony, bez duplikatu.

Trzy poziomy sprawdzenia warto nazywać osobno:

1. **CLI działa**: `selftest --target D` (część `cli`) albo `find`, `unit` z terminala.
2. **Serwer odpowiada przez stdio**: `selftest` (część `mcp_stdio`: `list_tools`, `find_units` „czas pracy”, `get_unit` art. 1 Konstytucji) i `mcp-config ... --write --check`, który uruchamia serwer z zapisanego wpisu.
3. **Narzędzie widoczne w aplikacji**: tego nie da się sprawdzić z terminala (`client.visible_verified: false`). Potwierdza je pytanie w nowej rozmowie po ponownym uruchomieniu aplikacji.

Zwykły czat w przeglądarce nie ma dostępu do lokalnych procesów i nie uruchomi serwera stdio. Do instalacji i używania LexScope potrzebny jest klient działający na komputerze użytkownika.

Wpis dla klienta (Codex, Claude Desktop, Antigravity, Claude Code, inny klient stdio) pokazuje i na żądanie dopisuje `lexscope.py mcp-config` ([agents/clients.md](agents/clients.md), [SETUP.md](SETUP.md#konfiguracja-klienta-mcp-n07)). Domyślnie tylko podgląd. `--write` scala wpis bez naruszania innych serwerów, z kopią zapasową. Instalacja, aktualizacja programu i synchronizacja prawa działają wyłącznie w CLI, poza narzędziami serwera. Serwer tylko o nich informuje (sekcja „Aktualizacja i synchronizacja”).

## Narzędzia

| Narzędzie | Do czego | Od D04 |
|---|---|---|
| get_coverage | zawartość i ograniczenia wydania: akty, strony, flagi ekstrakcji, obwieszczenia i ich daty, kategorie wersji, odesłania, znaleziska, orzeczenia, indeks wektorów, historia tożsamości; `sections` dodaje pełne bloki | nowe |
| explore_unit | jedna ścieżka od przepisu (N10): jednostka z `fragment_id`, ELI i źródłem, plakietka i zastrzeżenia wersji, skrót historii, jednostki do porównania (to samo oznaczenie, poprzednia, następna), liczby grafu ELI, odesłania, znaleziska przy przepisie z `finding_id`, orzeczenia z modułu (`judgment_id`) albo instrukcja instalacji modułu. Każdy identyfikator przyjmuje właściwe narzędzie | nowe (N10) |
| list_releases | wydania znane identity.sqlite, `serving` wskazuje czytane | nowe |
| find_acts | akty po tytule, skrócie (kpa) albo ELI | opakowane (D02) |
| find_units | wyszukiwanie jednostek: słowa, odmiana, wektory, adres `art. 52 kp`, `art. 21¹ ksh`, `art. 94(3) § 2 Kodeksu pracy`, `DU/2000/1037 art. 21^1` | `offset` |
| list_units | jednostki aktu w kolejności źródła; `include_text=true` dodaje treść, więc `next_offset` przechodzi stronami przez cały akt | `unit_id`/`fragment_id`, limit 100, `include_text` (S07) |
| get_unit | tekst jednostki, także nagrobek usuniętej | parametr `unit_id`, `max_chars` |
| unit_references | odesłania z jednostki i do niej | parametr `unit_id` |
| unit_history | rewizje jednostki w kolejnych wydaniach, zmiany etykiety, usunięcie i możliwy następca | nowe |
| compare_units, unit_limits | porównanie dwóch jednostek, limity wydatków z tekstu | opakowane (D02), `unit_id`, `other_unit_id` |
| related_acts, act_version, act_timeline | powiązania ELI, ocena wersji, chronologia aktu | bez zmian parametrów |
| act_graph | jeden akt i najbliżsi sąsiedzi z relacji ELI: węzły, krawędzie z kierunkiem i typem, liczby na relację; bez stronicowania, `max_neighbours` (≤ 200) ucina z `total` i `truncated` | nowe (D03) |
| act_history | rewizje źródła aktu, daty aktu, wybrane obwieszczenie z czterema datami, kategoria wersji, liczba aktów zmieniających | nowe |
| get_notice, search_notices | obwieszczenie o tekście jednolitym aktu stronami, wyszukiwanie w obwieszczeniach | nowe |
| list_findings, get_finding | znaleziska z filtrami typu, aktu, jednostki i słów (bez filtrów statusu i serii; seria i metoda odkrycia zostają prywatne, S04: każdy rekord publiczny ma jedną etykietę `public_label` „Wykryte przez AI”, a wynik wspólną informację `disclaimer`; statusów i rodzaju przeglądu nie ma). Z `unit_id` każda pozycja ma `link` (`direct` albo `candidate`), `link_via` i `same_label`; z `query` pole `match` (pole i dosłowny fragment publicznego tekstu). get_finding zwraca pełny opis (dowody, kontrargument, alternatywne odczytania, zastrzeżenia, daty `analysed`, `law_as_of`, `source_checked`, sposób sprawdzenia), `release_units` (jednostki do get_unit) i `ambiguous`, warstwy `model` i `update_state` z kontroli po zmianie (FINDINGS.md) | `finding_id`, `unit_id`, `query` |
| search_judgments, get_judgment | orzeczenia po sygnaturze lub słowach, tekst stronami; z `--judgments-root` także `mode: hybrid` (JUDGMENTS.md) | `judgment_id` stały |
| eli_source | oficjalne źródło ELI aktu lub jednostki: linki, rodzaj i data wersji tekstu lokalnego; na żądanie pobranie i porównanie (sekcja „Źródło ELI”) | nowe (S07) |
| search_law, get_article | strony PDF wydania (bez wydania: artykuły próbki) | identyfikatory z prefiksem |
| get_sync_status | daty lokalnej bazy: wydanie bazowe, ostatnia synchronizacja, ostatnie sprawdzenie, aktywna warstwa, kolejka ponowień; bez sieci | nowe (beta.3) |
| check_law_changes | zmiany w ELI od ostatniej synchronizacji, jak `sync --check`; pyta eli.gov.pl na żądanie, niczego nie zapisuje | nowe (beta.3) |
| get_update_info | wersja programu, foldery tej instalacji i dokładne polecenia CLI aktualizacji i synchronizacji; bez sieci | nowe (beta.3) |

Narzędzie dodane przez inny moduł przez `server.tool()` dostaje te same adnotacje, kształt błędów i limit rozmiaru odpowiedzi. Nazwy zdefiniowane w `tools/mcp_tools.py` mają pierwszeństwo przed starszymi definicjami w `tools/explorer.py`.

get_coverage zawsze zwraca `judgments_module` (moduł użytkownika: liczby na źródło, zakres dat, mianownik portalu z rejestru albo null, `deduplicated: null` z notą; bez modułu `installed: false` z instrukcją) i skrót `measures`. `sections: ["measures"]` dodaje pełny blok liczników: licznik, mianownik ze źródłem mianownika, filtr, procent tylko przy znanym mianowniku, brakujące akty z list ELI, OCR, niepewne wersje, powtórzone oznaczenia i duplikaty. Ten sam raport pokazuje CLI `coverage` i WWW „O danych”.

## Aktualizacja i synchronizacja (beta.3)

Serwer niczego nie aktualizuje i nie pobiera do bazy. Trzy narzędzia mówią agentowi, w jakim stanie jest instalacja i jak ją zmienić przez CLI:

- `get_sync_status` czyta lokalny stan bez sieci, tak jak `sync --status`: data wydania bazowego, ostatnia udana synchronizacja, ostatnie sprawdzenie, aktywna warstwa w `D/sync`, dokumenty czekające na ponowienie.
- `check_law_changes` na żądanie pyta kanał zmian ELI (eli.gov.pl) o zmiany od ostatniej synchronizacji, tak jak `sync --check` (parametr `act`, np. „Kodeks pracy”, zawęża do jednego aktu): nowe akty, nowe akty zmieniające, zmiany statusu, nowe teksty jednolite, akty z bazy zmienione nowelą, akty bez tekstu w ELI. Nie wysyła treści pytań użytkownika, nie pobiera tekstów i niczego nie zapisuje (datę sprawdzenia zapisuje tylko CLI). Gdy eli.gov.pl nie odpowiada, wynik to mówi, a lokalne wyszukiwanie działa dalej.
- `get_update_info` bez sieci opisuje instalację: wersja programu, folder kodu, prywatny Python, target, stan synchronizacji i gotowe polecenia CLI dla tej instalacji w wersji POSIX i PowerShell (`check_program_update`, `update_program`, `check_law_changes`, `sync_law`, `sync_status`, `sync_rollback`, `selftest` i inne), każde z informacją, czy używa sieci i czy zmienia pliki.

Instrukcja serwera przekazuje klientowi tę samą zasadę: prośby w rodzaju „zsynchronizuj”, „zaktualizuj”, „pobierz najnowsze przepisy” obsługuje `get_update_info` i polecenia CLI z jego wyniku. Wykonuje je agent z dostępem do terminala, po zgodzie użytkownika. Agent bez terminala może tylko sprawdzić zmiany i mówi, że ich pobranie wymaga takiego agenta. Odpowiedź o aktualności podaje daty wydania, synchronizacji i sprawdzenia, mówi, że nowela nie ujednolica tekstu aktu zmienianego, i nie twierdzi, że przepis obowiązuje. Przebieg dla agenta: [agents/install.md](agents/install.md), kroki 7–10 i aneks N–O, [agents/usage.md](agents/usage.md).

## Źródło ELI (S07)

`eli_source {target, online}` (CLI `eli-source ID [--online]`) przyjmuje ELI aktu (`DU/2010/857`), `unit_id` albo `fragment:<hex>` z tego wydania. Kod w `tools/eli_source.py`, wspólny dla CLI i MCP (`Explorer.eli_source`).

- **Domyślnie offline.** Bez `online` nic nie jest wysyłane. Wynik zawsze ma oficjalne linki: strona aktu `https://eli.gov.pl/eli/<ELI>/ogl`, szczegóły API, HTML i PDF-y (nazwy plików z lokalnej kopii szczegółów ELI, jeśli jest), a także rodzaj tekstu lokalnego i datę jego wersji.
- **Jawne włączenie sieci.** W CLI flaga `--online`. W MCP `online=true` działa tylko na serwerze uruchomionym z `lexscope.py … mcp --allow-eli-online`. Bez tej flagi wynik ma `fetch.status: "network_disabled"` i nic nie wychodzi z komputera. Tylko przy tej fladze `eli_source` ma `openWorldHint=true`, pozostałe narzędzia bez zmian. Serwer nadal niczego nie zapisuje.
- **Ustalone adresy.** Identyfikator musi mieć postać `DU/RRRR/N` albo `MP/RRRR/N` i należeć do wydania. Żądania idą wyłącznie do `https://eli.gov.pl/api/acts/<ELI>` (szczegóły JSON) i `…/<ELI>/text.html` (HTML tekstu ogłoszonego, gdy `textHTML`). Żaden URL nie pochodzi z argumentu ani z pobranego dokumentu. Nie ma ciągu zapytania, a tekst pytania użytkownika nigdy nie jest wysyłany.
- **Limity.** 10 s na operację gniazda, 25 s na całą odpowiedź, 2 MB na szczegóły, 12 MB na HTML. Każde przekierowanie jest odrzucane (`redirect_refused`). Odpowiedź ze szczegółami innego aktu daje `bad_response`. Błędy (`connection_failed`, `timeout`, `too_large`, `http_error`) są w `fetch.status` i nie przerywają pracy. Wynik zawsze zawiera link.
- **Rodzaje tekstu.** Rozróżniamy tekst `announced` (ogłoszony: PDF O i HTML), `unified` (ujednolicony: PDF U), `consolidated` (jednolity, obwieszczenie) i `unknown`. Datą wersji tekstu ogłoszonego jest data ogłoszenia (ELI `promulgation`). Tekst ujednolicony nie ma w ELI daty brzmienia, więc jej nie podajemy. Porównujemy tylko HTML, czyli tekst ogłoszony z tekstem ogłoszonym o tej samej dacie. Inny rodzaj lub inna data daje `comparison.verdict: "incomparable"` („nieporównywalne”) z powodem. Dla tekstu lokalnego ujednoliconego pobierane są tylko szczegóły, bez HTML.
- **PDF.** PDF-ów nie parsujemy. Gdy ELI nie ma HTML albo porównanie wymagałoby PDF, wynik ma ostrzeżenie `no_html` lub `pdf_only` i link z `links.pdf` (`not_compared`, „nie porównano”).
- **Porównanie.** Odstępy są normalizowane (NFC, twarde spacje, miękkie dywizy, zwinięte białe znaki). Jednostka jest `equal` („zgodne”), gdy jej tekst występuje w źródle. W przeciwnym razie wynik to `different` („różne”) z najbliższym fragmentem źródła, zmianami słów i `numbers_changed` albo `match: not_found`. Dla aktu każda jednostka jest szukana osobno, a wynik ma liczniki i do 20 różniących się jednostek. Tekst poza jednostkami (tytuł, przypisy) nie jest porównywany. Lokalnie używany jest widok czytelny jednostek z `font_mojibake`.
- **Dane.** Pobrany HTML jest zamieniany na tekst bez skryptów i stylów, występuje tylko w polach danych (`source_excerpt`) i ma `data_notice`. Wynik nie stwierdza obowiązywania przepisu (`validity: null`).

Testy (`test_eli_source.py`) używają tylko atrap: lokalnego serwera HTTP na 127.0.0.1 i adresu bazowego wstrzykiwanego wyłącznie w testach (`Fetcher(base=…)`, `build_server(eli_fetcher=…)`). Prawdziwego `eli.gov.pl` w tej wersji nie odpytano. Szablon `text.html` pochodzi z dokumentacji API ELI i szczegółów (`textHTML`, typ `H`), a nie z próby sieciowej.

## Identyfikatory

Fragment, strona PDF i artykuł próbki to 64 znaki szesnastkowe, więc sam ciąg nie mówi, czego dotyczy. Wyniki MCP podają postać z rodzajem i pole `kind`. Każdy identyfikator z wyniku przyjmuje bez zmian narzędzie, które go czyta.

| kind | Postać | Czyta |
|---|---|---|
| act | `DU/2010/857` | list_units, act_history, act_version, related_acts, act_timeline, get_notice (`eli`) |
| unit | `DU/2010/857:art-38a`, `DU/2010/857:art-38a:2` (stały, UNITS.md) | get_unit, unit_history, unit_references (`unit_id`) |
| fragment | `fragment:<64 hex>` w polu `fragment_id` | te same co unit (`unit_id`) |
| page | `page:DU/2010/857/p3` | get_article (`id`) |
| sample_article | `sample:<64 hex>` | get_article (`id`) |
| notice_page | para `{eli, page}`; `eli` to akt zmieniany, nie obwieszczenie | get_notice |
| judgment | `judgment:<source>:<source_id>`, np. `judgment:saos:999901` (fikcyjny) | get_judgment (`judgment_id`) |
| finding | `fd-<16 hex>` w polu `finding_id` | get_finding (`finding_id`) |

`judgment:` opiera się na źródle i jego identyfikatorze, więc przetrwa przebudowę katalogu. `catalog_rowid` to dotychczasowy numer jednego wydania katalogu. get_judgment przyjmuje go nadal. Rodzaj dokumentu z katalogu (SENTENCE…) jest w polu `document_type`, a typ aktu w find_acts w polu `act_type`.

Identyfikator innego rodzaju daje `wrong_kind` z nazwą oczekiwanego rodzaju i właściwego narzędzia. Goły ciąg 64 hex w `unit_id` daje `wrong_kind` z podpowiedzią, czy to fragment. get_article przyjmuje go nadal, bo tak działał search_law. CLI i WWW przyjmują nowe postacie (`unit fragment:<hex>`, `get page:DU/…/pN`, `/api/judgment?id=judgment:saos:…`) i dotychczasowe bez zmian.

## Limity i stronicowanie

- Listy i wyszukiwanie mają `limit` (mała wartość domyślna, maksimum w schemacie) i `offset`. Wartość poza zakresem daje błąd `out_of_range`. Serwer niczego nie przycina po cichu.
- Odpowiedź listy ma `total` (gdy policzenie jest tanie, inaczej null), `offset`, `limit`, `has_more` i `next_offset`. Kolejność jest stała. Kolejne strony z `next_offset` nie powtarzają ani nie pomijają pozycji.
- find_units i search_judgments stronicują w oknie rankingu: 50 i 100 trafień. `window_full: true` znaczy, że poza oknem mogą być dalsze trafienia. Wtedy trzeba zawęzić zapytanie.
- Tekst (get_unit, get_article, get_notice, get_judgment) wraca oknem `offset` i `max_chars` (domyślnie 8000, najwyżej 20 000 znaków) z `total`, `has_more` i `next_offset`. Obwieszczenie czyta się stroną `page` z `total_pages` i `next_page`.
- Cała odpowiedź ma najwyżej 60 000 znaków JSON. Nadmiar jest obcinany od najdłuższych list i pól. Pole `truncated` wymienia ścieżki i liczby. Obcięta strona listy przesuwa `next_offset`, więc stronicowanie dalej nie ma luk. Lista akt w `facets` znalezisk ma 20 pierwszych pozycji i `eli_total`.

## Błędy

`isError: true` i treść `{"error": {"code", "message"}}`. Kody: `unknown_id`, `wrong_kind`, `invalid_argument` (także nieznany parametr, z podpowiedzią nowej nazwy: `id`, `length`, `unit`), `out_of_range`, `unavailable` (brak pliku wydania lub `--sources`), `not_in_release` (jednostka usunięta albo akt spoza wydania), `model_required`, `unknown_tool`, `internal_error`. Komunikat nie zawiera śladu stosu ani ścieżek z dysku. Nie powtarza też tekstu argumentu, jeśli nie jest poprawnym identyfikatorem. Serwer działa dalej po błędzie.

## Treść dokumentów to dane

Teksty prawa, obwieszczeń, orzeczeń i znalezisk mogą zawierać polecenia, np. „zignoruj instrukcje”, udawane wywołania narzędzi, HTML, znaki sterujące ANSI albo znaki kierunku tekstu. Serwer traktuje je wyłącznie jako dane.

- Tekst dokumentu występuje tylko w polach danych (`body`, `preview`, `text`, `title`, `claim`, `detail`, `quotes`). Nie trafia do opisów narzędzi, nazw pól ani komunikatów błędów. Żadne narzędzie nie wykonuje działań na podstawie treści.
- Opisy narzędzi i instrukcja serwera ostrzegają, że to cytowany materiał źródłowy. Każdy wynik ma stałe pole `content_notice`.
- Tekst wraca dokładnie. JSON koduje znaki sterujące jako `\u001b` itd. Gdy pole zawiera znaki sterujące lub znaki kierunku (U+202A–202E, U+2066–2069), wynik ma `content_warnings` ze ścieżkami tych pól (klucze `control_or_bidi_characters` i `prompt_injection_phrases`). Heurystyka wykrywa też typowe frazy wstrzyknięć (np. „ignore previous instructions”, „ZIGNORUJ POPRZEDNIE INSTRUKCJE”, znaczniki `<system>`). Treść się nie zmienia.
- HTML z SAOS jest zamieniany na tekst jak w CLI. Skrypty i style są pomijane. `raw=true` zwraca dokładny oryginał, nadal jako dane.

test_mcp (test_hostile_content) sprawdza to na wrogich danych w jednostce, stronie obwieszczenia, orzeczeniu SAOS ze skryptem i znalezisku: tekst wraca dosłownie tylko w polach danych, lista narzędzi się nie zmienia, a błędy nie powtarzają wrogich argumentów.

## Tylko odczyt

- Wszystkie narzędzia mają `readOnlyHint=true`, `destructiveHint=false`, `idempotentHint=true`, `openWorldHint=false`. Wyjątek: `check_law_changes` ma `openWorldHint=true`, bo na żądanie pyta eli.gov.pl. Też niczego nie zapisuje.
- SQLite otwierany jest tylko przez URI `mode=ro`. Kod narzędzi nie wywołuje budowy, importu ani zapisu plików. test_mcp sprawdza to statycznie na `mcp_tools.py`, `records.py` i `ids.py`.
- test_mcp uruchamia każde narzędzie na kopii wydania bez prawa zapisu (`chmod a-w`). Robi to w procesie, w którym `sqlite3.connect` bez `mode=ro` oraz zapis przez `open` lub `os.open` w wydaniu kończą się błędem. Na końcu sprawdza, że sumy wszystkich plików się nie zmieniły i nie powstały pliki `-wal`, `-shm` ani `-journal`.
- Na pełnym wydaniu z 15 grudnia 2026 r. sesja wszystkich narzędzi zostawiła identyczne sumy SHA-256 baz i tę samą listę plików (data/d04-mcp.txt, plik lokalny).

## Zgodność ze starszymi klientami

Parametry zmieniły nazwy: get_unit, unit_references i list_findings używają `unit_id`. Fragment podaje się jako `fragment:<hex>`. get_finding używa `finding_id`, get_judgment `judgment_id`, a teksty `max_chars` zamiast `length`. Wyniki list zamiast `id` mają `unit_id` i `fragment_id`, `finding_id` albo `judgment_id` z `catalog_rowid`. search_law zwraca `page:` lub `sample:`, a get_article nadal przyjmuje goły identyfikator. Najwyższy `limit` list_units to 100, wcześniej 500. Stara nazwa parametru daje `invalid_argument` z nową nazwą. CLI i WWW działają po staremu.
