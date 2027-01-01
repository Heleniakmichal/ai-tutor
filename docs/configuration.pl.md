# Konfiguracja

[README po polsku](../README.pl.md) · English: [configuration.md](configuration.md)

Rozpoznawanie i syntezę mowy w telefonie, Supertonic, worker głosowy, telemetrię i test obciążeniowy opisuje tylko [wersja angielska](configuration.md#supertonic-voice-worker-telemetry-and-load-test).

Ustawienia pochodzą ze zmiennych środowiskowych albo z pliku `.env` w repozytorium (`scripts/setup.sh` tworzy go z [`.env.example`](../.env.example);
prawdziwe zmienne środowiskowe mają pierwszeństwo). Stare nazwy z prototypu nadal działają jako zapasowe.

| Zmienna (stara nazwa) | Domyślnie | Znaczenie |
|---|---|---|
| `AI_TUTOR_HOME` | folder repozytorium | potrzebne tylko, gdy pakiet jest zainstalowany gdzie indziej |
| `AI_TUTOR_ENV_FILE` | `<home>/.env` | inna ścieżka pliku `.env` |
| `AI_TUTOR_STATE_DIR` (`AL_VOICE_CALL_STATE`) | `<home>/state` | token dostępu (chmod 600), identyfikator sesji |
| `AI_TUTOR_MODELS_DIR` (`AL_VOICE_MODELS`) | `<home>/models` | pliki Whisper / Kokoro / Piper |
| `AI_TUTOR_WEB_DIR` | `<home>/web` | strona |
| `AI_TUTOR_DEVICE_TTS` | `1` | [synteza mowy w telefonie](configuration.md#speech-synthesis-on-the-phone) (po angielsku); `0` = mówi tylko serwer |
| `AI_TUTOR_PORT` (`AL_VOICE_CALL_PORT`) | `8765` | port serwera (zawsze tylko 127.0.0.1) |
| `AI_TUTOR_PUBLIC_MODE` | *(brak)* | `cloudflare` tylko na serwerze opublikowanym przez Cloudflare Tunnel: ostrzejsze zasady logowania, wymaga `AI_TUTOR_PUBLIC_HOST` i backendu `api` ([bezpieczeństwo](security.md#public-mode-behind-a-cloudflare-tunnel)) |
| `AI_TUTOR_PUBLIC_HOST` | *(brak)* | **zalecane za `tailscale serve`**: nazwa hosta z linku https (`<maszyna>.<tailnet>.ts.net`). Inne nagłówki `Host` dostają **421** (to też utrudnia DNS rebinding); ciasteczko jest `Secure`, gdy host nie jest localhost. Brak = obsługiwany każdy host |
| `AI_TUTOR_AGENT_TIMEOUT` (`AL_VOICE_CALL_AGENT_TIMEOUT`) | `150` | po ilu sekundach tura jest przerywana |
| `AI_TUTOR_AGENT` (`AL_VOICE_CALL_AGENT`) | `opencode` | backend: `opencode` albo `api` ([Claude API](#backend-claude-api-ai_tutor_agentapi)). Każda inna wartość to nazwa agenta OpenCode zamiast `ai-tutor-voice` (**wtedy uprawnieniami zarządzasz sam**) |
| `AI_TUTOR_ANTHROPIC_API_KEY` | *(brak)* | klucz backendu `api`. Nie trafia do logów, do przeglądarki ani do procesów potomnych |
| `AI_TUTOR_API_DAILY_TURNS` / `AI_TUTOR_API_DAILY_USD` | `200` / `0.50` | twarde dzienne limity backendu `api` (`0` = nic nie wysyłaj) |
| `AI_TUTOR_API_HISTORY_CHARS` | `24000` | ile rozmowy backend `api` przechowuje i wysyła (2000..200000) |
| `AI_TUTOR_DATABASE_URL` | *(brak)* | backend `api`: `postgresql://użytkownik:hasło@host:port/baza` dla [zapisanych rozmów i notatek](#zapisane-rozmowy-i-notatki-backend-api-z-postgresem). Traktowany jak klucz API (nie trafia do logów ani do procesów potomnych) |
| `AI_TUTOR_NOTES_CHARS` | `8000` | ile znaków notatek trafia do instrukcji lektora (0..100000; `0` = żadne) |
| `AI_TUTOR_AGENT_DIR` | `~/.config/opencode/agents` | gdzie instalowany jest plik agenta |
| `AI_TUTOR_OPENCODE_BIN` | *(wyszukiwany, patrz niżej)* | pełna ścieżka do `opencode`. Gdy jest ustawiona, to **jedyny** kandydat: błędna wartość jest zgłaszana, a nie po cichu pomijana |
| `AI_TUTOR_OPENCODE_STANDALONE` | `0` | `1` = `opencode run --standalone` (prywatny serwer na turę; wolniej, izolowanie) |
| `AI_TUTOR_OPENCODE_SERVICE` | `~/.local/state/opencode/service.json` | tylko do przerwania trwającej tury po rozłączeniu (w miarę możliwości) |
| `AI_TUTOR_MODEL_SONNET` / `AI_TUTOR_MODEL_HAIKU` | `claude-agent/sonnet` / `claude-agent/haiku` | identyfikatory dla `opencode run --model` (zob. `opencode models`) |
| `AI_TUTOR_EFFORT` (`AL_VOICE_EFFORT`) | `default` | ogólny wysiłek rozumowania, gdy na stronie wybrano *Default*: `default` (bez wariantu), `low`, `medium` albo `high`. Model końcowy = id + `#<effort>`; wybrany wysiłek **zastępuje** wariant wpisany już w `AI_TUTOR_MODEL_*` (np. `claude-agent/sonnet#max` + Low -> `claude-agent/sonnet#low`); przy `default` id jest użyte tak, jak zapisano. Literówka = `default` plus ostrzeżenie w `--check` |
| `AI_TUTOR_NAME` | `Al` | imię lektora (tytuł strony, przedstawianie się) |
| `AI_TUTOR_LEARNER_NAME` | `the learner` | jak lektor się do Ciebie zwraca |
| `AI_TUTOR_LEARNER_LANGUAGE` | `Polish` | Twój język ojczysty (lektor i tak odpowiada wyłącznie po angielsku) |
| `AI_TUTOR_CONTEXT_DIR` | *(wyłączone)* | opcjonalny projekt kontekstowy **tylko do odczytu**, zob. niżej |
| `AI_TUTOR_TTS` (`AL_VOICE_CALL_TTS`) | `kokoro:af_heart` | domyślny głos, `kokoro:<nazwa>` lub `piper:<nazwa>` |
| `AI_TUTOR_FALLBACK_VOICE` (`AI_TUTOR_FALLBACK_TTS`) | `en_US-lessac-medium` | głos Piper używany, gdy domyślny nie jest zainstalowany (nazwa albo `piper:<nazwa>`). Domyślny ma licencję **tylko do badań**: w pełni swobodna konfiguracja w [THIRD_PARTY_NOTICES](../THIRD_PARTY_NOTICES.md) (`scripts/setup.sh --fallback-voice en_GB-alba-medium`) |
| `AI_TUTOR_END_PHRASE` (`AL_VOICE_END_PHRASE`) | `that's over for now` | fraza, którą mówisz, by wysłać turę (maks. 80 znaków) |
| `AI_TUTOR_END_TIMEOUT_MS` (`AL_VOICE_END_TIMEOUT_MS`) | `10000` | cisza, po której to, co powiedziano, zostaje wysłane bez frazy (1000-120000) |
| `AI_TUTOR_SPEED` (`AL_VOICE_CALL_SPEED`) | `0.95` | szybkość mowy, 0,7 .. 1,3 |
| `AI_TUTOR_KOKORO_MODEL` (`AL_VOICE_KOKORO_MODEL`) | `kokoro-v1.0.onnx` | plik modelu Kokoro (fp32; int8 jest wolniejszy na typowym CPU) |
| `AI_TUTOR_FIRST_CHUNK` (`AL_VOICE_CALL_FIRST_CHUNK`) | `48` | maks. liczba znaków pierwszego wypowiadanego fragmentu (mniejsze opóźnienie) |
| `AI_TUTOR_STT_MODEL` (`AL_VOICE_STT_MODEL`) | `small.en` | nazwa folderu w `<models>/whisper/` (`base.en` = ok. 1,3 s szybciej, mniej dokładnie; trzeba go dodać samemu) |
| `AI_TUTOR_THREADS` (`AL_VOICE_THREADS`) | `4` | liczba wątków CPU dla Whisper i Kokoro |
| `AI_TUTOR_BEAM` (`AL_VOICE_BEAM`) | `5` | rozmiar wiązki Whisper |
| `AI_TUTOR_VENV`, `AI_TUTOR_PYTHON_VERSION` | `./.venv`, `3.10` | używane przez skrypty `scripts/*.sh` |

Dostępne głosy (jeśli zainstalowane): Kokoro `af_heart`, `af_bella`, `af_nicole`, `bf_emma`, `am_michael`, `am_fenrir`, `bm_george`; Piper
`en_US-lessac-medium`, `en_US-lessac-high`, `en_GB-cori-high`, `en_GB-alba-medium` (dodatkowe: `scripts/setup.sh --with-voice piper:en_GB-alba-medium`).

**Głos zapasowy a licencja.** Domyślny zapasowy głos Piper `en_US-lessac-medium` jest trenowany na danych z licencją *tylko do badań* (Blizzard 2013).
Normalnie mówi Kokoro (Apache-2.0), więc zwykle zapasowego nie słychać, ale jeśli chcesz zestaw darmowy dla każdego, także komercyjnie, przełączasz to jednym
ustawieniem (domyślna wartość zostaje, dopóki jej nie zmienisz):

```bash
scripts/setup.sh --fallback-voice en_GB-alba-medium     # pobiera alba ZAMIAST lessac (z sumą kontrolną) i zapisuje poniższą linię w .env
# albo ręcznie w .env:  AI_TUTOR_FALLBACK_VOICE=en_GB-alba-medium    (CC BY 4.0, wymagane podanie autorstwa)
#                       AI_TUTOR_FALLBACK_VOICE=en_GB-cori-high      (domena publiczna, wolniejszy)
```
Szczegóły i tekst atrybucji: [THIRD_PARTY_NOTICES.md](../THIRD_PARTY_NOTICES.md).

## Backend Claude API (`AI_TUTOR_AGENT=api`)

Zamiast OpenCode serwer może sam wołać Claude API ([ADR 0005](adr/0005-claude-api-directly.md)). Domyślnie nadal działa
OpenCode.

```bash
# w .env (chmod 600)
AI_TUTOR_ANTHROPIC_API_KEY=...     # klucz z Claude Console; przedpłacone środki, bez automatycznego doładowania
AI_TUTOR_AGENT=api
```

Potem `scripts/setup.sh` (albo `uv pip install --require-hashes -r requirements.txt`, dla pakietu `anthropic`), `python -m
ai_tutor --check` i restart serwera.

* **Modele:** Haiku (`claude-haiku-5-5`, domyślny) albo Sonnet (`claude-sonnet-5-6`). Przeglądarka, w której kiedyś wybrano
  model, zachowuje ten wybór.
* **Effort:** Low / Medium / High to `output_config.effort` w API; **Default** oznacza tu Low (albo `AI_TUTOR_EFFORT`).
* **Pamięć:** serwer trzyma rozmowę w `state/conversations/` (tryb 600). Z każdą turą wysyłane jest ok. 24 000 ostatnich znaków
  (`AI_TUTOR_API_HISTORY_CHARS`); starsze tury są usuwane bez komunikatu na stronie. **New conversation** i **Sign out** kasują
  plik.
* **Koszt:** płatność za tokeny z Twojego klucza. Każde żądanie ma w logu liczby tokenów i szacowany koszt. Twardy dzienny limit
  wstrzymuje wysyłanie: `AI_TUTOR_API_DAILY_TURNS` (200) i `AI_TUTOR_API_DAILY_USD` (0.50). Nic nie jest ponawiane.
* **Wiadomości:** przycisk nazywa się **What's in the news?**: jedno wyszukiwanie w sieci (0,01 USD plus tokeny), wysyłane bez
  rozmowy, imienia i języka. Linki pod odpowiedzią to wyniki wyszukiwania; odpowiedź zwykle nie wskazuje, z którego korzysta.
  Wyszukiwanie musi być włączone dla organizacji w Claude Console.
* **Czego brakuje w porównaniu z OpenCode:** czytania projektu kontekstowego (`AI_TUTOR_CONTEXT_DIR`): nie ma pytań o notatki,
  CV i projekty, znika **What's new in my project?**, a tryb Interview nie opiera się na Twoich materiałach. Nie ma też instrukcji
  z konfiguracji OpenCode, identyfikatorów `AI_TUTOR_MODEL_*`, automatycznego przejścia na inny model ani otwierania rozmowy w
  OpenCode.
* **Prywatność:** Anthropic dostaje tekst każdej tury, instrukcje lektora i przechowywaną historię. Usuwa dane z API w ciągu 30
  dni, z wyjątkami (naruszenie zasad użytkowania: do 2 lat; wymogi prawne). Każdej innej osobie korzystającej z Twojej instancji
  trzeba to powiedzieć.

## Gdzie program szuka `opencode`

W tej kolejności (`python -m ai_tutor --check` pokazuje, co zadziałało: `opencode binary: found via nvm: <ścieżka>`):

1. `AI_TUTOR_OPENCODE_BIN` (pełna ścieżka). Jeśli jest ustawiona, ale błędna (brak pliku / brak prawa do wykonania), test to zgłasza i **nic innego nie jest próbowane**.
2. `PATH`
3. zwykłe foldery instalacji: `~/.opencode/bin`, `~/.local/bin`, `/usr/local/bin`, `/opt/homebrew/bin`, `~/.volta/bin`, `~/.bun/bin`,
   `~/.npm-global/bin`, `~/.local/share/pnpm` (`$PNPM_HOME`), skróty asdf
4. nvm: `$NVM_BIN`, potem `$NVM_DIR` (domyślnie `~/.nvm`) `/versions/node/*/bin`, **od najnowszej wersji Node**
5. fnm: `~/.local/share/fnm` / `~/.fnm` (`$FNM_DIR`), alias domyślny, potem zainstalowane wersje od najnowszej

Gdy nic nie znaleziono, test wypisuje przeszukane miejsca i podpowiada: `not found on PATH or in the usual places - set
AI_TUTOR_OPENCODE_BIN=/full/path/to/opencode (find it with `command -v opencode` in a shell where it works)`.

**Pułapka nvm:** `opencode` zainstalowany przez npm leży w `~/.nvm/versions/node/<wersja>/bin/` i jest na `PATH` tylko w powłokach, które
załadowały nvm (terminal uruchomiony przez usługę, cron, IDE czy `ssh host polecenie` nvm nie ma). W nazwie folderu jest **wersja** Node,
więc po `nvm install` / aktualizacji Node ścieżka się zmienia. Wyszukiwanie wybiera najnowszą wersję, w której jest `opencode`; jeśli ustawiasz
`AI_TUTOR_OPENCODE_BIN`, użyj stałego dowiązania (`ln -s "$(command -v opencode)" ~/.local/bin/opencode`), a nie ścieżki z wersją. Usługa systemd ma
`PATH` zapisany na sztywno przez `scripts/install-service.sh` (dodaje folder, w którym znaleziono `opencode` i `node`): **uruchom go ponownie po
aktualizacji Node.**

## Ścieżki w `.env`

Pisz pełne ścieżki, `~/...` lub `$HOME/...` (tylko istniejące zmienne środowiskowe). `~nazwa/...` to **katalog domowy innego użytkownika**
(`~Projects/cv` to literówka za `~/Projects/cv`): program zatrzymuje się z jedną linijką, np.
`AI_TUTOR_CONTEXT_DIR is not a usable path ('~Projects/cv'): '~Projects' means the home of a user called 'Projects', and there is no such user. Did you mean '~/Projects/cv'?`
(`python -m ai_tutor --check` pokazuje to jako wiersz `FAIL` i wykonuje pozostałe testy). Nic nie jest zgadywane, a błędne
`AI_TUTOR_CONTEXT_DIR` nigdy po cichu nie wyłącza projektu kontekstowego tylko do odczytu.

## Opcjonalnie: projekt kontekstowy tylko do odczytu

Ustaw `AI_TUTOR_CONTEXT_DIR=/sciezka/do/folderu` (albo `~/sciezka/do/folderu`) w `.env` (folder z CV, notatkami do rozmów, dziennikiem nauki ... ; ścieżka bez spacji) i uruchom
`.venv/bin/python -m ai_tutor.agent_policy install` (albo `scripts/setup.sh --context-dir /sciezka/do/folderu`). Wtedy lektor może ten folder **czytać**
(nigdy zapisywać), tryb **Interview** korzysta z Twoich plików CV/przygotowania, jeśli istnieją, a na stronie pojawia się **What's new in my project?**.
Reguły uprawnień są generowane ze ścieżki - tryb tylko-do-odczytu wymusza polityka uprawnień OpenCode, nie tylko prompt ([bezpieczeństwo](security.md)).
Bez tej zmiennej nie ma żadnego prawa odczytu i model nie zobaczy niczego Twojego poza tym, co powiesz.


## Zapisane rozmowy i notatki (backend `api` z Postgresem)

Opcjonalnie ([ADR 0006](adr/0006-conversations-and-notes-in-postgres.md)). Wiele zapisanych rozmów, te same na każdym
urządzeniu, na którym się logujesz, oraz Twoje notatki dla lektora.

```bash
# w .env (chmod 600); baza i rola muszą istnieć, rola musi móc tworzyć tabele
AI_TUTOR_DATABASE_URL=postgresql://USER:PASSWORD@127.0.0.1:PORT/DATABASE    # np. lokalny koniec tunelu SSH

.venv/bin/python -m ai_tutor.db migrate                        # utwórz / zaktualizuj tabele (serwer też to robi)
.venv/bin/python -m ai_tutor.db status                         # wersja schematu, liczba wierszy, czas jednego zapytania
.venv/bin/python -m ai_tutor.db import-note notatki.md [NAZWA] # tekst lub markdown; ta sama nazwa zastępuje notatkę
.venv/bin/python -m ai_tutor.db notes                          # lista; delete-note NAZWA usuwa
```

Po zmianie `.env` zrestartuj serwer. `python -m ai_tutor --check` pokazuje, czy baza jest osiągalna.

* **Nic nie jest zapisywane bez Twojej zgody.** Strona pyta raz. **Not now** zostawia wszystko tak jak bez bazy. W **Chats**
  możesz włączyć zapisywanie później albo je wyłączyć (zapisane rozmowy zostają, dopóki ich nie usuniesz). Rozmowa otwarta
  w chwili zgody staje się pierwszą zapisaną.
* **Źródłem prawdy jest baza**, przeglądarka trzyma tylko kopię rozmowy widocznej na ekranie. **New conversation** i **Sign
  out** nie usuwają niczego, co zapisane.
* **Usuwanie** (jednej albo wszystkich, w **Chats**) od razu usuwa wiersze. Notatek nie usuwa. Kopie zapasowe bazy trzymane
  są w tej instalacji 60 dni, więc po tym czasie usunięta rozmowa znika całkowicie.
* **Tytuły** to Twoje pierwsze słowa; bez dodatkowego wywołania modelu.
* **Gdy baza albo tunel nie działa**, rozmowa działa dalej. Wiadomości czekają w `state/db-outbox.json` (tryb 600), są
  zapisywane po powrocie, a strona mówi, że jeszcze nie są zapisane. Lista, otwieranie i usuwanie mówią, że się nie da.
  Rozmowa, której serwer nie ma w pamięci, jest kontynuowana bez wcześniejszych wiadomości i strona też to mówi.
* **Notatki** są wysyłane do Anthropic z każdą odpowiedzią, w kolejności nazw, do `AI_TUTOR_NOTES_CHARS` znaków (reszta jest
  ucinana). Działają od importu (w ciągu minuty), także bez zgody na zapisywanie rozmów.
* **Koszt:** długie rozmowy i notatki oznaczają więcej wysyłanego tekstu. Do zapytania trafia tylko ostatnie
  `AI_TUTOR_API_HISTORY_CHARS` znaków rozmowy; w bazie zostaje całość.
* Jeden proces serwera na bazę: odpowiada z pamięci i tylko on zapisuje rozmowy.
