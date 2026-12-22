# Samouczek: od instalacji do sprawdzonego cytatu

Około 15 minut, z czego większość to pobieranie i budowa indeksu. Zakładamy instalację według [INSTALL.md](INSTALL.md) z danymi w `data` (`setup --target data`). `P` to `.venv/bin/python`, w Windows `.venv\Scripts\python.exe`. Wyniki poniżej pochodzą z wydania o stanie źródeł na 16.12.2026 i są skrócone.

## 1. Instalacja

```sh
uv sync --locked
$P lexscope.py doctor
$P lexscope.py setup --target data --profile basic --release-tag v0.1.0-beta.4 \
  --release-download --dev --dev-trust-key KLUCZ --non-interactive
$P lexscope.py setup --verify --target data
```

`KLUCZ` to testowy klucz publiczny z opisu wydania (beta jest podpisana kluczem testowym). Albo uruchom sam `setup --release-tag v0.1.0-beta.4 --dev --dev-trust-key KLUCZ` i odpowiedz na pytania kreatora.

## 2. Pierwsze pytanie: art. 1 Konstytucji

```sh
$P lexscope.py find "art. 1 Konstytucji" --limit 1
```

```json
{"mode": "address",
 "results": [{"eli": "DU/1997/483", "label": "Art. 1",
   "unit_id": "DU/1997/483:art-1", "flags": ["tentative"],
   "preview": "Art. 1. Rzeczpospolita Polska jest dobrem wspólnym wszystkich obywateli.",
   "title": "Konstytucja Rzeczypospolitej Polskiej z dnia 2 kwietnia 1997 r."}]}
```

`find` rozpoznał adres przepisu (`mode: address`). `unit_id` to stały identyfikator jednostki. Flaga `tentative` znaczy, że podział aktu na jednostki jest automatyczny.

Wyszukiwanie słowami też działa: `find "dobrem wspólnym wszystkich obywateli"`. Wielkość liter i polskie znaki nie mają znaczenia.

## 3. Pełny tekst: art. 52 Kodeksu pracy

```sh
$P lexscope.py unit DU/1974/141:art-52
```

Najważniejsze pola wyniku:

- `body`: tekst artykułu, m.in. „§ 2. Rozwiązanie umowy o pracę bez wypowiedzenia z winy pracownika nie może nastąpić po upływie 1 miesiąca od uzyskania przez pracodawcę wiadomości o okoliczności uzasadniającej rozwiązanie umowy.”
- `title`: „Ustawa z dnia 26 czerwca 1974 r. Kodeks pracy.”
- `source` i `page_start`: `DU-1974-141-U.pdf`, strona 38, czyli tekst ujednolicony z ELI.
- `url`: https://eli.gov.pl/eli/DU/1974/141/ogl
- `status`: `current` według metadanych ELI.

Tekst pochodzi z PDF i bywa poszarpany (pojedyncze słowa w osobnych wierszach w § 1). Cytuj go dosłownie i nie poprawiaj na oko.

## 4. Sprawdzenie cytatu

```sh
$P lexscope.py eli-source DU/1974/141:art-52
```

Wynik podaje rodzaj lokalnego tekstu (`text_kind_pl`: „tekst ujednolicony”), linki do strony aktu, API i HTML w eli.gov.pl oraz `validity: null`. Narzędzie nie stwierdza, które brzmienie obowiązuje w danym dniu. Status ELI to metadana rejestru. Otwórz link i porównaj cytat z oficjalnym tekstem. `eli-source … --online` pobiera dane z eli.gov.pl i porównuje tekst, ale tylko dla tekstu ogłoszonego o tej samej dacie. Dla tekstu ujednoliconego wynik brzmi „nieporównywalne”.

`history DU/1974/141:art-52` pokazuje rewizje tej jednostki w kolejnych wydaniach.

## 5. Widok czytelny i oryginał

W części aktów PDF ma błędne kodowanie czcionki (np. `∏` zamiast `ł`). Takie jednostki mają flagę `font_mojibake`. `unit` pokazuje je domyślnie z polskimi znakami, a `unit ID --raw` zwraca oryginał. Oba widoki mają tę samą długość, więc pozycje w tekście się zgadzają. Jednostki odczytane przez OCR mają flagę `ocr_unverified`.

## 6. Znalezisko AI

```sh
$P lexscope.py findings --eli DU/1974/141 --limit 3
$P lexscope.py finding ID_Z_LISTY
```

Każde znalezisko ma etykietę **Wykryte przez AI** i tę samą informację:

> Znaleziska pochodzą z automatycznej analizy. Nie przeszły niezależnej weryfikacji prawniczej. Mogą zawierać błędy lub pomijać istotny kontekst.

Pełny opis zawiera metodę, dowody, kontrargumenty, daty analizy i sprawdzenia źródła oraz odsyłacze do jednostek wydania. Z odsyłacza przejdziesz do przepisu przez `unit`, a z przepisu wrócisz przez `findings --unit UNIT_ID`. `findings` bez filtrów podaje łączną liczbę znalezisk w polu `total`.

## 7. To samo przez asystenta AI

```sh
$P lexscope.py mcp-config codex --write --check
```

Zamiast `codex` możesz podać `claude-desktop` albo `antigravity` ([agents/clients.md](agents/clients.md)). Uruchom klienta ponownie i zapytaj:

- „Co mówi art. 1 Konstytucji?”
- „Pokaż art. 52 Kodeksu pracy i podaj źródło.”
- „Czy przy Kodeksie pracy są jakieś znaleziska?”

Asystent wywoła `find_units`, `get_unit` i `list_findings`. Wszystkie narzędzia tylko czytają. Asystent wysyła rozmowę i wyniki narzędzi do swojego dostawcy modelu.

## Dalej

- Akty historyczne: `find "…" --history`.
- Obwieszczenia i odesłania między przepisami: profil `extended`.
- Wyszukiwanie semantyczne: opcjonalny model ([INSTALL.md](INSTALL.md#opcjonalne-dodatki)).
- Orzeczenia NSA z JuDDGES: eksperymentalnie, pobierane wyłącznie na Twój komputer ([JUDGMENTS.md](JUDGMENTS.md)).
