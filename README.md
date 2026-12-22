# LexScope

Lokalna wyszukiwarka polskiego prawa dla ludzi i asystentów AI. Udostępnia wiersz poleceń (CLI) i serwer MCP tylko do odczytu. Działa na Twoim komputerze, na CPU, bez kluczy API i bez kont. Po instalacji wyszukiwanie działa offline.

**Wersja 0.1.0-beta.5.** Beta do testów. Program aktualizuje się na prośbę tym samym adresem co instalacja, a lokalną bazę można na żądanie dosynchronizować z ELI. Kod i paczki danych są podpisane kluczem testowym (`signing: dev`), dopóki właściciel nie opublikuje klucza produkcyjnego ([INSTALL.md](INSTALL.md#podpis-wydania)). Przeglądarka WWW (`web`) jest eksperymentalnym prototypem i nie jest rozwijana w tej wersji.

W kopii tekstów DU/2015/2044 i DU/2015/2297 usunęliśmy dane kontaktowe z formularzy. Miejsca zmian są oznaczone. Oryginały są dostępne w [ELI 2044](https://eli.gov.pl/eli/DU/2015/2044/ogl) i [ELI 2297](https://eli.gov.pl/eli/DU/2015/2297/ogl).

Opcjonalnie możesz dołączyć wyszukiwanie po znaczeniu: gotowy, podpisany indeks Qwen3 Embedding 0.6B (`--semantic small`) i model w lokalnej Ollamie ([MODEL.md](MODEL.md#qwen3-embedding)). Wektory korpusu nie są liczone na Twoim komputerze. Wersja podstawowa działa bez modelu.

## Instalacja, aktualizacja i nowe przepisy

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

Asystent pobiera ZIP wydania, sprawdza sumę SHA-256 i podpis, przygotowuje prywatnego Pythona bez zmian w systemie, pokazuje plan i po jednej zgodzie instaluje przepisy w katalogu użytkownika (Windows `%LOCALAPPDATA%\LexScope`, macOS `~/Library/Application Support/LexScope`, Linux `~/.local/share/lexscope`). Potem sprawdza art. 1 Konstytucji i wyszukiwanie „czas pracy”, a po osobnej zgodzie dopisuje LexScope do ustawień aplikacji (Codex, Claude Desktop, Antigravity, Claude Code) z kopią zapasową.

Zwykły czat w przeglądarce, bez dostępu do plików i terminala, nie zainstaluje LexScope i nie uruchomi lokalnego serwera MCP. Potrzebny jest asystent działający na Twoim komputerze.

**Aktualizacja programu.** Asystent sprawdza, czy na GitHubie jest nowsza wersja (także testowa), i pokazuje plan. Po zgodzie instaluje nowy program obok starego, sprawdza podpis, zachowuje przepisy, ustawienia i wyszukiwanie po znaczeniu, poprawia wpis w aplikacji i uruchamia test. Działa też dla instalacji beta.1 i beta.2. Na aktualnej wersji niczego nie pobiera. Po aktualizacji trzeba ponownie uruchomić aplikację AI.

**Nowe przepisy.** Wydanie zawiera akty opublikowane do dnia wydania. Sprawdzenie zmian pyta ELI, co pojawiło się od ostatniej synchronizacji, i nie zmienia przepisów ani wyszukiwania - zapisuje tylko datę i wynik sprawdzenia (widoczne w `sync --status`). Synchronizacja, po Twojej zgodzie, pobiera z eli.gov.pl nowe akty, teksty jednolite i zmiany statusu (zwykle kilkadziesiąt MB, około minuty) jako osobną warstwę obok wydania. Nie ma procesów w tle ani serwera pośredniczącego. Ustawa zmieniająca nie zmienia lokalnego tekstu aktu zmienianego, dopóki ELI nie opublikuje tekstu ujednoliconego. Asystent mówi o tym wprost i podaje daty: wydania, ostatniej synchronizacji i sprawdzenia.

Instalacja ręczna, aktualizacja, synchronizacja i odinstalowanie: [INSTALL.md](INSTALL.md). Dalej: [samouczek](TUTORIAL.md), [klienci MCP](agents/clients.md), [instrukcja dla agentów](agents/install.md), [użycie](agents/usage.md).

## Co zawiera wydanie

Stan źródeł na 16 grudnia 2026 r., teksty i metadane z ELI Kancelarii Sejmu (eli.gov.pl).

| | Liczba |
|---|---:|
| Akty razem | 20 937 |
| Konstytucja i ustawy | 10 010 (Konstytucja i 10 009 ustaw) |
| Rozporządzenia | 10 927 |
| Jednostki (artykuły, paragrafy, punkty) | 326 744 |
| Zakres domyślny wyszukiwania | 14 618 aktów (Konstytucja, 3690 ustaw, 10 927 rozporządzeń) |
| Akty historyczne (`find --history`) | 6319 ustaw |
| Znaleziska „Wykryte przez AI” | 458 w tej becie, stan lokalny podaje `findings` (pole `total`) |

Ograniczenia, o których trzeba wiedzieć:

- **Tekst pochodzi z PDF.** Część dokumentów to skany odczytane przez OCR bez ręcznej weryfikacji (flaga `ocr_unverified`). Tabele i kolumny bywają spłaszczone. Narzędzie oznacza takie miejsca flagami, nie poprawia tekstu na domysł.
- **Indeksy górne i przypisy.** Numery takie jak art. 21¹ odczytujemy z położenia znaków w PDF, więc art. 21¹ i art. 211 to osobne przepisy. W skanach (OCR) i pojedynczych aktach indeks mógł zostać spłaszczony (flaga `suspected_superscript`). `unit` i `get_unit` pokazują rozpoznane przypisy w osobnym polu `footnotes`, bez stopek i nagłówków stron. Nierozpoznany przypis zostaje w tekście. Tekst zapisany w bazie zwraca `--raw`. Szukać można po `art. 21¹ ksh`, `art. 21(1) ksh`, `art. 21[1]` i `art. 21^1`.
- **Czytelny widok.** W 3826 aktach PDF ma błędne kodowanie czcionki (np. `∏` zamiast `ł`). `unit` i `get_unit` pokazują domyślnie widok z polskimi znakami tej samej długości. Oryginał zwraca `unit --raw` (w MCP `raw: true`).
- **Braki.** Akty bez odczytanego tekstu nie weszły do wydania, np. DU/1938/479 (PDF ucięty w obu źródłach). Pełna historia rozporządzeń nie jest w tej wersji objęta.
- **Statusy ELI** („obowiązujący”, „uchylony” itd.) to metadane rejestru, nie ocena obowiązywania przepisu na dany dzień. Narzędzie nie dowodzi, że brzmienie obowiązuje.
- **Synchronizacja nie ujednolica tekstów.** Nowela trafia do bazy jako osobny akt. Akt zmieniany zachowuje tekst sprzed zmiany do czasu tekstu ujednoliconego w ELI. Skany bez warstwy tekstowej i akty bez pliku w ELI mają tylko metadane.
- **Brak gwarancji kompletności i aktualności.** Przed użyciem cytatu sprawdź go w oficjalnym źródle. Każdy wynik ma link do eli.gov.pl.

Liczba ok. 2,7 mln rekordów orzeczeń, podawana we wcześniejszych opisach projektu, dotyczy prac badawczych autora. Nie jest częścią wydania. Orzeczeń nie rozpowszechniamy w żadnej postaci.

**Orzeczenia a dane osobowe.** Orzeczenia możesz pobrać sam, bezpośrednio ze źródła (moduł opcjonalny, poza wydaniem). Mogą one zawierać niezanonimizowane dane osobowe. Po pobraniu to użytkownik je przetwarza i to on odpowiada za podstawę, zakres i bezpieczeństwo tego przetwarzania. LexScope nie anonimizuje pobranych orzeczeń. Jeśli asystent AI czyta je przez MCP, ich fragmenty trafiają do dostawcy jego modelu.

## Rozmiary

Rozmiar transferu i rozmiar po instalacji to różne liczby. Indeks wyszukiwania (FTS5) powstaje na Twoim komputerze.

| Część | Pobranie | Na dysku |
|---|---:|---:|
| Kod (ZIP wydania) | ok. 2 MB | ok. 7 MB |
| uv, Python 3.12 (jeśli brak zgodnego) i zależności | ok. 60 MB | ok. 150 MB |
| Akty, format lite-1 (wymagane) | ok. 188 MB | ok. 1,6 GB po instalacji; budowa indeksu ok. 40 s |
| Znaleziska (wymagane w profilu basic) | ok. 0,5 MB | ok. 2,7 MB |
| Synchronizacja z ELI (na żądanie, `sync`) | pierwsza ok. 100 MB, kolejne zwykle kilka do kilkudziesięciu MB | ok. 30 MB na warstwę, trzy ostatnie zostają do wycofania (w teście 135 MB z pobranymi PDF-ami) |
| Indeks semantyczny Qwen small (opcjonalny, `--semantic small`) | ok. 1,43 GB w 4 podpisanych częściach | ok. 1,4 GB, szczyt w trakcie ok. 2,5 GB |
| Model `qwen3-embedding:0.6b` w Ollama (do indeksu Qwen small) | ok. 640 MB od Ollama | jw. |
| Model `sdadas/mmlw-e5-small` (opcjonalny, starsza ścieżka semantyczna, profil extended) | ok. 488 MB od producenta | ok. 958 MB |
| Historia: obwieszczenia i odesłania (opcjonalna) | rozmiar w planie `setup --dry-run` | jw. |
| JuDDGES `pl-nsa`, orzeczenia NSA (opcjonalne, eksperymentalne) | ok. 31 GB z Hugging Face | znacznie więcej, szacunek w planie |

Razem instalacja podstawowa: ok. 250 MB pobrania i ok. 2 GB na dysku (zmierzone na Linuksie: 1,63 GB danych, 97 MB kodu ze środowiskiem).

Model i orzeczenia pobierasz bezpośrednio od ich producentów, po jawnej zgodzie ([INSTALL.md](INSTALL.md#opcjonalne-dodatki)). JuDDGES nie jest częścią wydania LexScope i nigdy go nie publikujemy.

## Znaleziska AI

Paczka zawiera kilkaset opisów możliwych usterek w aktach, np. odesłań do uchylonych przepisów albo niespójnych dat w metadanych. Każde znalezisko ma jedną etykietę **Wykryte przez AI** i wspólną informację:

> Znaleziska pochodzą z automatycznej analizy. Nie przeszły niezależnej weryfikacji prawniczej. Mogą zawierać błędy lub pomijać istotny kontekst.

Znalezisko podaje metodę, dowody, kontrargumenty i odsyłacz do przepisu w wydaniu (`findings`, `finding ID`, w MCP `list_findings`, `get_finding`).

## Licencje i pochodzenie

| Część | Warunki |
|---|---|
| Kod, testy, dokumentacja | MIT ([LICENSE](LICENSE)) |
| Własne opracowania danych (struktura bazy, podział na jednostki, indeksy, relacje, historia, wektory) i znaleziska | CC BY 4.0 w zakresie praw przysługujących autorowi |
| Teksty aktów normatywnych i dokumenty urzędowe | nie są przedmiotem prawa autorskiego (art. 4 ustawy o prawie autorskim), licencja ich nie obejmuje |
| Próbka Konstytucji w `sample/` | materiał Lexifiny na CC0 1.0 ([sample/README.md](sample/README.md)) |
| Model MMLW | Apache-2.0 według karty modelu; nie rozpowszechniamy go |
| JuDDGES | według warunków zbioru (karta: CC BY 4.0 dla opracowania), pobierasz go sam |
| Zależności Pythona | licencje autorów, instaluje je `uv sync` |

<!-- project:attribution -->
**Oznaczenie autorstwa opracowań na CC BY 4.0:** LexScope, Mateusz Kardas, https://github.com/mateuszkardas/lexscope, CC BY 4.0
([Creative Commons Uznanie autorstwa 4.0 Międzynarodowe (CC BY 4.0)](https://creativecommons.org/licenses/by/4.0/deed.pl)). Wskaż ten adres i to, czy zmieniłeś materiał. Nazwa projektu,
autor i adres pochodzą z `tools/project.json`.
<!-- /project:attribution -->

Każda paczka ma katalog `LICENSES/` z zakresem, źródłem, datą i wymaganymi oznaczeniami. Pełna macierz: [SOURCES.md](SOURCES.md), skrót: [NOTICE](NOTICE).

## Prywatność

LexScope nie wysyła Twoich zapytań nigdzie i nie otwiera portu sieciowego. Sieć jest potrzebna tylko do instalacji i aktualizacji (GitHub, pakiety Pythona), synchronizacji i sprawdzania zmian (eli.gov.pl, bez treści pytań), opcjonalnego modelu, JuDDGES oraz `eli-source --online`. Model Qwen działa w Ollamie wyłącznie przez adres lokalny 127.0.0.1. Asystent AI wysyła jednak treść rozmowy i wyniki narzędzi (fragmenty przepisów, znaleziska) do swojego dostawcy modelu, według jego zasad.

## Dokumentacja

[INSTALL.md](INSTALL.md) · [TUTORIAL.md](TUTORIAL.md) · [MCP.md](MCP.md) · [SYNC.md](SYNC.md) · [SETUP.md](SETUP.md) · [PACKAGES.md](PACKAGES.md) · [FINDINGS.md](FINDINGS.md) · [MODEL.md](MODEL.md) · [JUDGMENTS.md](JUDGMENTS.md) · [SOURCES.md](SOURCES.md)

Próbka w `sample/` (preambuła i 243 artykuły Konstytucji) służy do testów bez pobierania danych: `lexscope.py index`, potem `search` i `get` ([sample/README.md](sample/README.md)).
