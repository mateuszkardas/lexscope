# Instalacja, aktualizacja i synchronizacja LexScope 0.1.0-beta.5

Najprościej: wklej jedno zdanie do asystenta AI, który ma dostęp do plików i terminala na Twoim komputerze (Codex, Claude Code, Antigravity). Asystent wykona kroki z [agents/install.md](agents/install.md) i zapyta Cię o zgodę dwa razy: na instalację i na zmianę ustawień aplikacji. Tym samym adresem zaktualizujesz program, a w aplikacji z dodanym LexScope sprawdzisz zmiany w prawie i pobierzesz je do lokalnej bazy.

<!-- project:install -->
**Repozytorium:** https://github.com/mateuszkardas/lexscope (LexScope, kod na MIT). Wydanie testowe 0.1.0-beta.5:
https://github.com/mateuszkardas/lexscope/releases/tag/v0.1.0-beta.5.

Otwórz pusty folder na komputerze w ChatGPT Desktop (Codex), Claude Desktop (Code) lub Google Antigravity i wklej do rozmowy jedno zdanie. Nie musisz znać wersji, folderów ani poleceń.

**Instalacja:**

```text
Zainstaluj mi LexScope według https://mkardas.com/prawo.md i sprawdź, czy mogę pytać o przepisy.
```

**Nowa wersja programu** (przepisy i ustawienia zostają):

```text
Zaktualizuj mi LexScope według https://mkardas.com/prawo.md
```

**Co się zmieniło w prawie** (tylko sprawdzenie, baza bez zmian):

```text
Sprawdź, co się zmieniło w prawie od ostatniej synchronizacji.
```

**Nowe przepisy do lokalnej bazy** (po Twojej zgodzie, zwykle kilkadziesiąt MB z eli.gov.pl):

```text
Zsynchronizuj mi prawo. Pobierz najnowsze ustawy i rozporządzenia.
```

Dwa ostatnie zdania działają w aplikacji, do której dodano LexScope. Jeśli asystent nie wie, o co chodzi, dopisz „według https://mkardas.com/prawo.md”.

Pod tym adresem jest ta sama instrukcja co https://github.com/mateuszkardas/lexscope/blob/v0.1.0-beta.5/agents/install.md.
<!-- /project:install -->

Ten plik opisuje te same kroki dla osoby, która woli wpisać polecenia sama. Gotowe polecenia PowerShell (5.1 i 7) i POSIX, ze zmiennymi do wklejenia, są w aneksie wykonawczym [agents/install.md](agents/install.md#aneks-wykonawczy-dla-agenta).

## Zanim zaczniesz

| | |
|---|---|
| System | Linux x86_64 (sprawdzony w becie). Windows 10/11 (x64, arm64) i macOS: polecenia opisane, testy w toku |
| Uprawnienia | zwykły użytkownik, bez administratora i sudo |
| Narzędzia | żadne. Bootstrap z ZIP-a pobiera przypięte uv 0.13.7 i, jeśli trzeba, prywatnego Pythona 3.12 |
| Miejsce | ok. 2 GB na instalację podstawową (dane 1,63 GB, kod ze środowiskiem ok. 100 MB) |
| Sieć | instalacja: ok. 250 MB (kod ok. 2 MB, narzędzia ok. 60 MB, akty ok. 188 MB, znaleziska ok. 0,5 MB); aktualizacja programu ok. 60 MB, a gdy zmienia się baza (przejście z beta.3 lub starszej) ok. 250 MB; synchronizacja prawa na żądanie, zwykle kilkadziesiąt MB z eli.gov.pl |
| Koszt | bezpłatnie, bez kont i płatnych API |

**Co wychodzi z komputera.** LexScope nie wysyła zapytań i nie otwiera portu poza lokalną przeglądarką `web` (tylko 127.0.0.1, na czas jej działania). Instalacja i aktualizacja pobierają kod i paczki danych z GitHub, uv z GitHub, Pythona i pakiety przez uv (PyPI, python-build-standalone). Sprawdzenie zmian i synchronizacja pytają wyłącznie eli.gov.pl i nie wysyłają treści Twoich pytań. Asystent AI wysyła treść rozmowy i wyniki narzędzi (fragmenty przepisów, znaleziska) do swojego dostawcy modelu.

## Gdzie trafia instalacja

| System | Katalog LexScope `L` |
|---|---|
| Windows | `%LOCALAPPDATA%\LexScope` |
| macOS | `~/Library/Application Support/LexScope` |
| Linux | `$XDG_DATA_HOME/lexscope`, domyślnie `~/.local/share/lexscope` |

Kod wydania to `L/lexscope-0.1.0-beta.5` (rozpakowany ZIP, w nim `.venv` i `data/bootstrap` z uv i Pythonem). Dane, czyli target instalacji, to `L/data`. Ścieżki ze spacjami i polskimi literami są obsługiwane. Poniżej `C` to katalog kodu, `D` to target, a `P` to `C/.venv/bin/python` (Windows: `C\.venv\Scripts\python.exe`).

## 1. Kod wydania

Pobierz ze strony wydania `v0.1.0-beta.5` plik `lexscope-0.1.0-beta.5-source.zip` i `lexscope-0.1.0-beta.5-source.zip.sha256`. Porównaj sumę przed rozpakowaniem: `sha256sum -c` (Linux), `shasum -a 256 -c` (macOS), `Get-FileHash` (Windows). Rozpakuj do `L`. Powstanie `L/lexscope-0.1.0-beta.5`. ZIP tagu z GitHuba (*Source code (zip)*) ma ten sam folder główny i tę samą zawartość, ale inne bajty. Jego zgodność sprawdza krok 2.

Git też działa: `git clone` i `git checkout v0.1.0-beta.5`, w dowolnym katalogu.

## 2. Środowisko (bootstrap)

```sh
sh "$C/bootstrap/lexscope-bootstrap.sh" --check --target "$D"     # plan, nic nie zmienia
sh "$C/bootstrap/lexscope-bootstrap.sh" --target "$D"
```

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File "$C\bootstrap\lexscope-bootstrap.ps1" -Check -Target $D
powershell -NoProfile -ExecutionPolicy Bypass -File "$C\bootstrap\lexscope-bootstrap.ps1" -Target $D
```

Bootstrap tworzy wyłącznie `C/.venv` i `C/data/bootstrap`. Nie zmienia PATH, profili, rejestru ani ExecutionPolicy (Bypass dotyczy tylko tego procesu). Na stdout wypisuje jeden obiekt JSON (`lexscope-bootstrap-1`), etapy idą na stderr. Opcje opisuje nagłówek każdego skryptu w katalogu `bootstrap/`.

Sprawdzenie podpisu kodu: `$P "$C/lexscope.py" package source-verify --release-tag v0.1.0-beta.5 --zip PLIK_ZIP --dev --dev-trust-key KLUCZ_TESTOWY`. Polecenie porównuje ZIP i rozpakowany kod z podpisanym manifestem wydania.

### Podpis wydania

Beta 0.1.0-beta.5 jest podpisana **kluczem testowym** (`signing: dev`, key id `bfca09b0f9c4200c`). Instalator wypisze ostrzeżenie `release_dev_signed`. Dopóki właściciel nie opublikuje klucza produkcyjnego, instalacja wymaga `--dev --dev-trust-key` z testowym kluczem publicznym `18aa47981b268659e156d13a1e7d4d16eca80fa1e1527be69d696835a5732ce5`. Porównaj go z opisem wydania. Klucz i kod pochodzą z tego samego kanału, więc podpis chroni przed uszkodzeniem i podmianą pliku, ale nie jest niezależnym potwierdzeniem pochodzenia.

## 3. Dane

Z terminala, interaktywnie: `$P "$C/lexscope.py" setup --target "$D" --profile basic --release-tag v0.1.0-beta.5 --release-download --dev --dev-trust-key KLUCZ_TESTOWY`. Gdy podasz `--target` i `--profile`, kreator pokazuje plan i zadaje jedno pytanie. Jeśli dodasz `--mcp codex`, zapyta osobno o zapis ustawień aplikacji.

Bez pytań (agent, skrypt): najpierw plan z `--dry-run --non-interactive --json`, potem to samo polecenie z `--release-download` zamiast `--dry-run`. Na stdout trafia jeden obiekt JSON. Na stderr trafiają etapy („Etap 1/3: instaluję przepisy”, „Przygotowuję wyszukiwanie tekstowe”), pobrane MB i sygnał życia co 15 s. Przy błędzie dostajesz konkretną wskazówkę (`error.hint`, w trybie tekstowym „Co dalej:”).

Przerwanie (Ctrl+C, kod 6): powtórz to samo polecenie, a instalacja wznowi się od miejsca przerwania. Pliki wydania już na dysku: `--package-dir KATALOG --offline` zamiast `--release-tag` i `--release-download`.

## 4. Sprawdzenie

```sh
"$P" "$C/lexscope.py" selftest --target "$D"
"$P" "$C/lexscope.py" --target "$D" find "art. 52 kp"
```

`selftest` sprawdza CLI (art. 1 Konstytucji przez identyfikator, „czas pracy”, znaleziska) i prawdziwą sesję MCP przez stdio (`list_tools`, `find_units`, `get_unit`). To potwierdza, że **CLI działa i serwer odpowiada z terminala**. Czy narzędzie jest **widoczne w aplikacji**, potwierdzi dopiero pytanie w nowej rozmowie po jej ponownym uruchomieniu.

## 5. MCP w kliencie AI

```sh
"$P" "$C/lexscope.py" clients --target "$D"                           # wykryci klienci i ich wpisy
"$P" "$C/lexscope.py" mcp-config codex --target "$D"                  # podgląd, nic nie zapisuje
"$P" "$C/lexscope.py" mcp-config codex --target "$D" --write --check  # scalenie, kopia, test
```

Wpis uruchamia `P C/lexscope.py --target D mcp`. Serwer czyta aktywne wydanie z `D/releases/ACTIVE` przy każdym starcie, więc aktualizacja danych nie wymaga zmiany wpisu. `--write` dopisuje LexScope obok innych serwerów i robi kopię zapasową. Istniejący wpis LexScope zastępuje, zamiast go dublować. Nie nadpisuje obcego serwera o nazwie `lexscope` (kod 3, `name_taken`). Zamiast `codex`: `claude-desktop`, `antigravity`, `claude` (Claude Code), `generic`. Lokalizacje plików: [agents/clients.md](agents/clients.md). Po zapisie uruchom aplikację ponownie.

## Aktualizacja programu

Każda wersja programu ma własny folder `L/lexscope-WERSJA`. Dane w `D` są wspólne i zostają. Od wersji 0.1.0-beta.3:

```sh
"$P" "$C/lexscope.py" update --check --target "$D"       # czy jest nowsza wersja (GitHub, także testowe), nic nie zmienia
"$P" "$C/lexscope.py" update --target "$D"               # plan: co zostanie pobrane i uruchomione
"$P" "$C/lexscope.py" update --target "$D" --yes         # aktualizacja
```

`update --yes` pobiera ZIP nowej wersji, porównuje jego SHA-256 z podpisanym manifestem (testowy klucz jest wbudowany w program) przed rozpakowaniem, tworzy obok nowy folder, uruchamia jego bootstrap (z numpy, jeśli używasz `--semantic small`), `package source-verify` i `setup` z nowym tagiem (niezmienione paczki danych zostają), zapisuje ponownie wpisy LexScope w aplikacjach (z kopią, bez duplikatów) i uruchamia `selftest`. Stary folder zostaje. Wynik podaje polecenie, którym usuniesz go później, gdy nowa wersja zadziała w aplikacji. Przerwaną aktualizację wznawia to samo polecenie. Na aktualnej wersji polecenie niczego nie pobiera. Po aktualizacji uruchom ponownie aplikację AI. Checkout Git aktualizujesz przez `git pull --ff-only` i bootstrap.

**Z beta.1 i beta.2** (bez polecenia `update`): rozpakuj kod 0.1.0-beta.5 do `L` (krok 1), uruchom jego bootstrap z tym samym `--target` (krok 2), potem `setup` z `--release-tag v0.1.0-beta.5` (krok 3; ta wersja ma poprawioną bazę, więc plan pokaże pobranie przepisów i znalezisk) i `mcp-config KLIENT --target "$D" --write --check` dla każdej aplikacji z wpisem LexScope (krok 5). Instalacja beta.1 to kod w `~/lexscope` i dane w `~/lexscope/data`: aktualizacja zachowuje ten target, a stary wpis z `--release` (`clients` oznacza go jako `fixed_release`) zostaje zamieniony na wpis z `--target`, bez duplikatu.

Nowe wydanie danych bez nowego programu: to samo `setup` z nowym tagiem. Nowe wydanie powstaje obok poprzedniego i przełącza się atomowo. Powrót: `package rollback --target "$D"`.

## Synchronizacja prawa z ELI

Wydanie zawiera akty opublikowane do dnia wydania. `sync` dokłada zmiany opublikowane później w ELI jako osobną warstwę w `D/sync`, obok niezmienionego wydania. Działa tylko na Twoje polecenie i łączy się wyłącznie z eli.gov.pl.

```sh
"$P" "$C/lexscope.py" sync --status --target "$D"        # daty: wydanie, ostatnia synchronizacja, ostatnie sprawdzenie
"$P" "$C/lexscope.py" sync --check --target "$D"         # co się zmieniło w ELI; baza bez zmian
"$P" "$C/lexscope.py" sync --dry-run --target "$D"       # plan: dokumenty, szacowany transfer i czas
"$P" "$C/lexscope.py" sync --target "$D" --yes           # synchronizacja
"$P" "$C/lexscope.py" sync --rollback --target "$D"      # powrót do poprzedniej warstwy
```

Pierwsza synchronizacja po instalacji pobrała w teście ok. 100 MB w ok. minutę, kolejne zwykle kilka do kilkudziesięciu MB. Bez nowych zmian w ELI polecenie niczego nie pobiera. Nowa warstwa jest włączana dopiero po sprawdzeniu. Przerwanie (kod 6) wznawia to samo polecenie bez ponownego pobierania. Kod 8 oznacza brak połączenia z eli.gov.pl: nic się nie zmieniło, wyszukiwanie działa. Kod 4: część dokumentów czeka na ponowienie, powtórz później to samo polecenie.

Ograniczenia: ustawa zmieniająca trafia do bazy jako osobny akt, a tekst aktu zmienianego zostaje sprzed zmiany, dopóki ELI nie opublikuje tekstu ujednoliconego. Akty bez pliku w ELI (`awaiting_text`) i skany bez warstwy tekstowej (`needs_ocr`) mają tylko metadane. Synchronizacja nie potwierdza, że przepis obowiązuje w danym brzmieniu. Budowa całego wydania od zera to osobna, deweloperska ścieżka ([SYNC.md](SYNC.md)).

## Naprawa

```sh
"$P" "$C/lexscope.py" doctor --target "$D"
"$P" "$C/lexscope.py" setup --verify --target "$D"
"$P" "$C/lexscope.py" setup --repair --target "$D" --release-tag v0.1.0-beta.5 --release-download --dev --dev-trust-key KLUCZ_TESTOWY
```

`--verify` sprawdza SHA-256 każdego pliku i niczego nie zmienia. `--repair` pobiera tylko uszkodzone części.

## Odinstalowanie

```sh
"$P" "$C/lexscope.py" uninstall --target "$D" --dry-run    # plan, nic nie usuwa
"$P" "$C/lexscope.py" uninstall --target "$D" --yes
```

Usuwa wyłącznie pliki LexScope: wydania, paczki, pobrane pliki, indeks semantyczny, ustawienia instalacji i wpisy MCP wskazujące tę instalację (z kopią konfiguracji). Nieznanych plików nie rusza. Kod z `.venv` i `data/bootstrap`, także foldery starszych wersji programu, usuwa podane na końcu polecenie końcowe (`rm -rf --` albo `Remove-Item -LiteralPath`), bo działający Python nie usunie sam siebie. Jeśli katalog `L` zawiera tylko pliki LexScope, polecenie usuwa cały `L`, a przy aktualizacji z beta.1 także stary kod `~/lexscope`. Checkoutu Git nie usuwa. Model w Ollama zostaje. Usuwa się go osobno: `ollama rm qwen3-embedding:0.6b`.

## Opcjonalne dodatki

| Dodatek | Jak | Pobranie | Na dysku |
|---|---|---:|---:|
| Wyszukiwanie po znaczeniu, indeks Qwen small | `--semantic small`, niżej | ok. 1,43 GB indeksu, model ok. 640 MB w Ollama | ok. 1,4 GB, szczyt ok. 2,5 GB |
| Historia: obwieszczenia o tekście jednolitym, odesłania między przepisami | `--profile extended` | w planie `--dry-run` | w planie |
| Model `sdadas/mmlw-e5-small` (starsza ścieżka semantyczna) | [MODEL.md](MODEL.md) | ok. 488 MB | ok. 958 MB |
| JuDDGES `pl-nsa`, orzeczenia NSA (eksperymentalne) | niżej | ok. 31 GB | baza ok. 94 GB (szacunek, niezmierzony) |

**Qwen small.** Wektory korpusu są gotowe w wydaniu (4 podpisane części, wznawiane). Na Twoim komputerze Ollama liczy tylko wektor pytania, przez adres 127.0.0.1. Ollamę instalujesz z oficjalnego instalatora ollama.com. Model `qwen3-embedding:0.6b` musi mieć digest `ac6da0dfba84`. Środowisko potrzebuje numpy, więc bootstrap uruchom z `--semantic` (PowerShell `-Semantic`). Potem:

```sh
"$P" "$C/lexscope.py" setup --target "$D" --semantic small --release-tag v0.1.0-beta.5 --release-download --ollama-pull --dev --dev-trust-key KLUCZ_TESTOWY
```

`--ollama-pull` to zgoda na pobranie modelu do Ollamy. Bez tej flagi plan pokazuje brakujący model. Wybór zapisuje się w instalacji i działa w `find`, MCP i `web`. Wyłączenie: `--semantic none`. Szczegóły: [MODEL.md](MODEL.md#qwen3-embedding).

**JuDDGES.** Orzeczenia nie są częścią wydania i nigdy ich nie publikujemy. Mogą zawierać niezanonimizowane dane osobowe, a po pobraniu to użytkownik je przetwarza. Moduł pobiera zbiór `JuDDGES/pl-nsa` bezpośrednio z Hugging Face, w przypiętej rewizji, po jawnej zgodzie na warunki zbioru. Ścieżka jest eksperymentalna. Setup nigdy jej nie uruchamia: `$P "$C/lexscope.py" sync judgments --source juddges-pl-nsa --target ORZECZENIA --download --dry-run`. Warunki: [JUDGMENTS.md](JUDGMENTS.md).

## Windows

- Używaj PowerShell 5.1 albo 7. Przed poleceniami z `--json` ustaw `$env:PYTHONUTF8 = '1'` i `[Console]::OutputEncoding = [Text.Encoding]::UTF8`, inaczej polskie znaki w wyniku mogą się zepsuć.
- Ścieżki podawaj w cudzysłowach albo przez zmienne (`$D`). PowerShell sam przekaże je z odpowiednim cytowaniem. Do usuwania i sprawdzania plików używaj `-LiteralPath`.
- W plikach JSON (Claude Desktop, Antigravity) każdy `\` w ścieżce jest podwójny. `mcp-config` robi to sam.
- Jeśli aplikacja AI trzyma otwarty `python.exe` albo plik konfiguracji, zapis lub odinstalowanie może się nie udać (`uninstall_locked`). Zamknij aplikację i powtórz.

Kody zakończenia, JSON i szczegóły instalatora: [SETUP.md](SETUP.md). Format paczek i podpisów: [PACKAGES.md](PACKAGES.md).
