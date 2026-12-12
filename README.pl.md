# ai-tutor

**Anglojęzyczny lektor głosowy, do którego dzwonisz z telefonu.** Otwierasz prywatną stronę na telefonie z Androidem, dotykasz **Call**
i rozmawiasz; lektor odpowiada głosem, delikatnie poprawia Twoje błędy i pamięta rozmowę. Wszystko działa na Twoim własnym komputerze:

* rozpoznawanie mowy: **faster-whisper** (`small.en`, procesor, bez karty graficznej),
* „mózg” lektora: agent **[OpenCode](https://opencode.ai)** (domyślnie Claude Sonnet, tylko do odczytu dzięki polityce uprawnień),
* głos lektora: **Kokoro** (domyślny, naturalny) albo **Piper** (szybki zapasowy),
* telefon łączy się z komputerem przez **Tailscale** (`tailscale serve`, HTTPS, tylko Twoja sieć tailnet).

English version: [README.md](README.md)

```
 ┌───────────────┐  HTTPS, tylko tailnet  ┌─────────────────────────────────────────────────────────────┐
 │ Telefon       │   (tailscale serve)    │ Twój komputer (Linux / WSL2)                                │
 │ strona Chrome │ ─────────────────────► │ serwer ai-tutor  127.0.0.1:8765  (token przy każdym żądaniu)│
 │ mikrofon+VAD  │                        │   1. Whisper STT   (lokalnie)   dźwięk -> tekst             │
 │               │                        │   2. agent OpenCode "ai-tutor-voice"  (sam tekst) ──────────┼──► dostawca modelu
 │ odtwarza      │ ◄───────────────────── │   3. Kokoro / Piper TTS (lokalnie)  tekst -> dźwięk         │     (Claude Sonnet)
 └───────────────┘   dźwięk, zdanie po    └─────────────────────────────────────────────────────────────┘
                     zdaniu (NDJSON)
```

**Prywatność w jednym zdaniu: Twój dźwięk nigdy nie opuszcza Twojego komputera.** Rozpoznawanie i synteza mowy są lokalne; do dostawcy
modelu (przez OpenCode) trafia wyłącznie *tekst* tego, co powiedziałaś/powiedziałeś, oraz tekst odpowiedzi lektora. Bez analityki, bez zasobów z CDN.

Więcej: [architektura](docs/architecture.md) · [model bezpieczeństwa](docs/security.md) · [szczegóły Tailscale](docs/tailscale-serve.md) ·
[rozwiązywanie problemów](docs/troubleshooting.md) · [benchmark (Sonnet vs Haiku)](docs/benchmark.md) · [licencje składników](THIRD_PARTY_NOTICES.md)
(dokumenty w katalogu `docs/` są po angielsku).

---

## 1. Czego potrzebujesz (lista kontrolna)

### Na komputerze (Linux albo Windows z WSL2 Ubuntu - z włączonym systemd)

- [ ] **Python 3.10+** - przetestowany **3.10.12** (inne wersje nie były testowane; wersje w `requirements.txt` powstały na 3.10, Linux x86_64)
- [ ] **[uv](https://docs.astral.sh/uv/)** (zalecany; `curl -LsSf https://astral.sh/uv/install.sh | sh`) - *albo* `python3 -m venv` + pip (na Ubuntu: `sudo apt install python3-venv`)
- [ ] **git**
- [ ] **OpenCode V2** (przetestowany: **2.4.5**, `opencode --version`), zalogowany **subskrypcją Claude** przez dostawcę **`claude-agent`**
      (`opencode auth login` -> *Claude Agent*; sprawdź: `opencode auth list` i `opencode models | grep claude-agent`).
      Instalacja przez npm: `npm install -g @opencode/cli` -> potrzebny **Node.js** (użyto v22; najwygodniej przez [nvm](https://github.com/nvm-sh/nvm)). Inne sposoby: https://opencode.ai/docs
- [ ] **Dysk:** zajętych będzie ok. **1,5 GB** (zmierzone: środowisko wirtualne 0,59 GB + modele 0,86 GB: Whisper 0,46, Kokoro 0,34, Piper 0,06); podczas instalacji miej **~3 GB wolnego** (pliki tymczasowe, cache pakietów). Dodatkowe głosy Piper: +60..115 MB każdy.
- [ ] **CPU/RAM:** zalecane 4+ rdzenie i 8+ GB RAM. Zmierzone na 4 vCPU: w spoczynku ok. **1,3-1,6 GB RSS** (załadowane Whisper + Kokoro), ok. **2,5 s pracy wszystkich rdzeni na jedną wypowiedź** (rozpoznawanie mowy) plus ok. 0,4 s CPU na sekundę mowy lektora. **GPU niepotrzebne.**
- [ ] `ffmpeg` **nie** jest potrzebny: jest dołączony w pakiecie Pythona `imageio-ffmpeg` (bez sudo). `espeak-ng` też (`espeakng-loader`).
- [ ] Internet do jednorazowej instalacji (ok. 1 GB pobierania) oraz później do dostawcy modelu.

### Na hoście Windows (tylko gdy komputer to Windows + WSL2)

- [ ] **Tailscale dla Windows**, zalogowany; w konsoli administratora Tailscale włącz **MagicDNS** i **HTTPS Certificates**
- [ ] WSL2 z systemd: `/etc/wsl.conf` -> `[boot]` `systemd=true`, potem jednorazowo `wsl --shutdown`
- [ ] `tailscale serve --bg 8765` uruchomione po stronie **Windows** (krok 6); wyłączanie: `tailscale serve --https=443 off`
- [ ] WSL **nie** startuje samo razem z Windows (zob. „Praca ciągła” niżej)

### Na telefonie (Android; pisane z myślą o Xiaomi **Redmi** z MIUI/HyperOS)

- [ ] Aplikacja **Tailscale**, zalogowana do **tej samej sieci tailnet** (dane komórkowe wystarczą - nie trzeba tej samej sieci Wi-Fi)
- [ ] **Chrome** (nie Mi Browser)
- [ ] **Uprawnienie do mikrofonu** dla Chrome (zezwól, gdy zapyta; albo Ustawienia -> Aplikacje -> Chrome -> Uprawnienia)
- [ ] Bateria: Ustawienia -> Aplikacje -> Zarządzaj aplikacjami -> **Chrome** i **Tailscale** -> Oszczędzanie baterii -> **Bez ograniczeń** (oraz zezwól Tailscale na Autostart)
- [ ] Opcjonalnie: menu Chrome -> **Dodaj do ekranu głównego**
- [ ] **Podczas rozmowy trzymaj ekran włączony** - zablokowany ekran kończy połączenie

### Opcjonalnie

- [ ] **Usługa użytkownika systemd**, żeby lektor działał cały czas (`scripts/install-service.sh`)
- [ ] Folder **projektu kontekstowego** (Twoje CV / notatki), który lektor może czytać - domyślnie wyłączony

---

## 2. Instalacja (do skopiowania)

```bash
# 1. pobierz kod
git clone <to repozytorium> ai-tutor && cd ai-tutor

# 2. jedno polecenie: środowisko wirtualne + przypięte pakiety + modele (z sumami kontrolnymi) + agent tylko-do-odczytu + kontrola
scripts/setup.sh
```

`scripts/setup.sh` można bezpiecznie uruchamiać wielokrotnie. Tworzy `.venv/`, instaluje `requirements.txt` (uv, a bez uv - pip), pobiera
Whisper `small.en`, Kokoro v1.0 i zapasowy głos Piper do `models/` (sprawdza SHA-256; wznawia przerwane pobieranie), tworzy `.env`, instaluje
agenta OpenCode `ai-tutor-voice` w `~/.config/opencode/agents/` i kończy poleceniem `python -m ai_tutor --check`.
Przydatne opcje: `--models-dir KATALOG`, `--from-models KATALOG` (użyj plików, które już masz), `--with-voice piper:en_GB-alba-medium`,
`--context-dir KATALOG`, `--python 3.10`, `--help`. Skrypt nigdy nie używa sudo.

```bash
# 3. pierwsze uruchomienie (na pierwszym planie, Ctrl+C zatrzymuje) - nasłuchuje tylko na 127.0.0.1:8765
.venv/bin/python -m ai_tutor
#    ... w logu pojawi się "models warm in ~3s", gdy Whisper i Kokoro są załadowane
```

```bash
# 4. (zalecane) uruchom jako usługę: startuje po zalogowaniu, restartuje się po awarii
scripts/install-service.sh
journalctl --user -u ai-tutor -f          # logi: same liczby, nigdy treść rozmów ani token
#    na serwerze Linux dodatkowo: sudo loginctl enable-linger $USER
```

```bash
# 5. szybki test lokalny na samym komputerze (dowolna przeglądarka): wypisz prywatny link i otwórz
scripts/show-link.sh                      # http://127.0.0.1:8765/#t=<token>   (token to sekret)
```

```powershell
# 6. wpuść telefon - Windows PowerShell (albo powłoka Linux: te same polecenia bez .exe)
tailscale serve --bg 8765                 # HTTPS tylko wewnątrz Twojego tailnetu
tailscale serve status                    # musi kończyć się napisem "(tailnet only)"
```

> **Nigdy nie używaj `tailscale funnel`.** Opublikowałoby to aplikację w publicznym internecie. Szczegóły: [bezpieczeństwo](docs/security.md), [Tailscale](docs/tailscale-serve.md).

```bash
# 7. link dla telefonu (nazwa z `tailscale status`, np. moj-pc.tail1234.ts.net)
scripts/show-link.sh --base-url https://<maszyna>.<tailnet>.ts.net
#    albo niech skrypt zapyta Tailscale CLI:  scripts/show-link.sh --auto
```

### Pierwsza rozmowa z telefonu

1. Wyślij link na telefon prywatnie (notatka do siebie, menedżer haseł, `tailscale file cp`).
2. Otwórz go **raz** w **Chrome** przy włączonym Tailscale. Token po `#t=` nigdy nie jest wysyłany na serwer: strona wymienia go na
   bezpieczne ciasteczko (ważne 90 dni) i usuwa z paska adresu. Robi się to raz na przeglądarkę.
3. Dotknij **Call**, zezwól na mikrofon i zacznij mówić. **Turę kończysz słowami "that's over for now"** (patrz niżej). Kółko pokazuje: *Listening -> Hearing you -> Thinking -> mówi*.
   Opcjonalnie: menu Chrome -> **Dodaj do ekranu głównego**. **Hang up** kończy rozmowę; **Mute** wycisza mikrofon.

### Opcje na stronie

| Element | Co robi |
|---|---|
| **Mode** | **Chat** (bez poprawek) · **Tutor** (domyślnie: powtarza Twoje zdanie poprawnie + najwyżej jedna krótka wskazówka) · **Strict** („Better: ...” przy każdym błędzie) · **Interview** (ćwiczenie rozmowy o pracę; korzysta z Twoich plików CV/przygotowania, jeśli ustawiono projekt kontekstowy, inaczej zaczyna od prośby o krótkie przedstawienie się) |
| **Model** | **Sonnet** (domyślny) albo **Haiku**. Jedna sesja OpenCode obsługuje oba, więc zmiana w trakcie rozmowy zachowuje historię. Sonnet zostaje domyślny: w benchmarku pierwszy tekst pojawiał się ok. 1,5 s wcześniej, a pierwszy dźwięk ok. 0,9 s wcześniej ([benchmark](docs/benchmark.md)) |
| **End phrase** | fraza wysyłająca Twoją turę (patrz wyżej); puste = `AI_TUTOR_END_PHRASE` serwera |
| **Send** / **Clear** | widoczne, gdy coś czeka na wysłanie: wyślij od razu / wyrzuć |
| **Voice** | zainstalowane głosy Kokoro/Piper (domyślnie `kokoro:af_heart`); zapamiętywane w przeglądarce |
| **Szybkość** | po stronie serwera: `AI_TUTOR_SPEED` (domyślnie 0,95; 1,0 = ustawienie modelu) |
| **Let me interrupt the tutor** | przerwanie lektora głosem (używaj słuchawek; domyślnie wyłączone; eksperymentalne) |
| **New conversation** | zaczyna nową sesję OpenCode |
| **What's new in my project?** | widoczny tylko z projektem kontekstowym: lektor zagląda do folderu i streszcza ostatnie zmiany |

### Jak zakończyć swoją wypowiedź (fraza końcowa)

Możesz zrobić kilkusekundową pauzę, żeby poszukać słowa: **pauza nie kończy Twojej tury.** Kończysz ją, mówiąc frazę -
domyślnie **"that's over for now"**.

1. Gdy mówisz, strona tnie Twoją mowę na *segmenty* przy krótkich pauzach (0,9 s) i rozpoznaje każdy w tle (`POST /api/segment`).
   To, co dotąd zrozumiano, widać w przerywanej bańce "You (not sent yet)".
2. Gdy tekst **kończy się frazą**, fraza jest usuwana, a cały tekst idzie jako **jedna** tura (`POST /api/text-turn`). Fraza w *środku* zdania
   ("I told him that's over for now because...") **nic nie wysyła**.
3. **Nigdy nie utkniesz:** po **10 s ciszy** (zabezpieczenie czasowe, odliczanie w linii podpowiedzi) to, co powiedziano, i tak zostanie wysłane; **Send**
   wysyła od razu (czeka na część, która jest jeszcze rozpoznawana); **Clear** wyrzuca tekst. Rozłączenie, Mute i "New conversation" też go czyszczą.
4. Sama fraza (bez niczego przed nią) jest ignorowana. Dopasowanie nie zależy od wielkości liter i interpunkcji i toleruje drobne pomyłki rozpoznawania
   ("that is over for now", "that's over for no", do dwóch końcowych słów typu "okay" / "thank you").

| Ustawienie | Domyślnie | Gdzie |
|---|---|---|
| `AI_TUTOR_END_PHRASE` (`AL_VOICE_END_PHRASE`) | `that's over for now` | `.env`; także pole **End phrase** na stronie (dla przeglądarki, puste = wartość serwera) |
| `AI_TUTOR_END_TIMEOUT_MS` (`AL_VOICE_END_TIMEOUT_MS`) | `10000` (dozwolone 1000-120000) | `.env` |

**Jak zmierzyć, czy fraza jest rozpoznawana** (w logu są tylko liczby, nigdy tekst): `journalctl --user -u ai-tutor | grep 'turn model='`
(albo terminal, w którym działa serwer). Każda tura kończy się np. `end=phrase segments=3 phrase_edits=0 since_speech_end_ms=3045
speech_end_to_first_audio_ms=6537`. `end=phrase|timeout|button` mówi, jak zakończono turę; po kilku dniach policz `phrase` względem reszty. Tura `timeout`/`button`
z małym `phrase_edits` (ok. 8 lub mniej) to zwykle fraza, którą Whisper usłyszał źle (przerywana bańka pokazuje, co usłyszał). Wskazówki:
[troubleshooting](docs/troubleshooting.md#my-end-phrase-is-not-recognised).

### Praca ciągła

* **Linux:** `scripts/install-service.sh` + `sudo loginctl enable-linger $USER` utrzymuje usługę bez logowania.
* **WSL2:** usługa działa, dopóki działa dystrybucja WSL. WSL **nie** startuje razem z Windows i zatrzymuje się, gdy jest bezczynne. *Pomysł
  niesprawdzony:* zadanie w Harmonogramie zadań Windows „Przy logowaniu” uruchamiające `wsl.exe -d Ubuntu --exec /bin/sh -c "sleep infinity"` utrzymuje
  dystrybucję (a z nią usługi użytkownika systemd). Dostosuj nazwę dystrybucji; tego nie dało się przetestować.

---

## 3. Konfiguracja

Ustawienia pochodzą ze zmiennych środowiskowych albo z pliku `.env` w repozytorium (`scripts/setup.sh` tworzy go z [`.env.example`](.env.example);
prawdziwe zmienne środowiskowe mają pierwszeństwo). Stare nazwy z prototypu nadal działają jako zapasowe.

| Zmienna (stara nazwa) | Domyślnie | Znaczenie |
|---|---|---|
| `AI_TUTOR_HOME` | folder repozytorium | potrzebne tylko, gdy pakiet jest zainstalowany gdzie indziej |
| `AI_TUTOR_ENV_FILE` | `<home>/.env` | inna ścieżka pliku `.env` |
| `AI_TUTOR_STATE_DIR` (`AL_VOICE_CALL_STATE`) | `<home>/state` | token dostępu (chmod 600), identyfikator sesji |
| `AI_TUTOR_MODELS_DIR` (`AL_VOICE_MODELS`) | `<home>/models` | pliki Whisper / Kokoro / Piper |
| `AI_TUTOR_WEB_DIR` | `<home>/web` | strona |
| `AI_TUTOR_PORT` (`AL_VOICE_CALL_PORT`) | `8765` | port serwera (zawsze tylko 127.0.0.1) |
| `AI_TUTOR_PUBLIC_HOST` | *(brak)* | **zalecane za `tailscale serve`**: nazwa hosta z linku https (`<maszyna>.<tailnet>.ts.net`). Inne nagłówki `Host` dostają **421** (to też utrudnia DNS rebinding); ciasteczko jest `Secure`, gdy host nie jest localhost. Brak = obsługiwany każdy host |
| `AI_TUTOR_AGENT_TIMEOUT` (`AL_VOICE_CALL_AGENT_TIMEOUT`) | `150` | po ilu sekundach tura jest przerywana |
| `AI_TUTOR_AGENT` (`AL_VOICE_CALL_AGENT`) | `ai-tutor-voice` | nazwa agenta dla `opencode run --agent`. **Każda inna = uprawnieniami zarządzasz sam** |
| `AI_TUTOR_AGENT_DIR` | `~/.config/opencode/agents` | gdzie instalowany jest plik agenta |
| `AI_TUTOR_OPENCODE_BIN` | z `PATH` | pełna ścieżka do `opencode` |
| `AI_TUTOR_OPENCODE_STANDALONE` | `0` | `1` = `opencode run --standalone` (prywatny serwer na turę; wolniej, izolowanie) |
| `AI_TUTOR_OPENCODE_SERVICE` | `~/.local/state/opencode/service.json` | tylko do przerwania trwającej tury po rozłączeniu (w miarę możliwości) |
| `AI_TUTOR_MODEL_SONNET` / `AI_TUTOR_MODEL_HAIKU` | `claude-agent/sonnet` / `claude-agent/haiku` | identyfikatory dla `opencode run --model` (zob. `opencode models`) |
| `AI_TUTOR_NAME` | `Al` | imię lektora (tytuł strony, przedstawianie się) |
| `AI_TUTOR_LEARNER_NAME` | `the learner` | jak lektor się do Ciebie zwraca |
| `AI_TUTOR_LEARNER_LANGUAGE` | `Polish` | Twój język ojczysty (lektor i tak odpowiada wyłącznie po angielsku) |
| `AI_TUTOR_CONTEXT_DIR` | *(wyłączone)* | opcjonalny projekt kontekstowy **tylko do odczytu**, zob. niżej |
| `AI_TUTOR_TTS` (`AL_VOICE_CALL_TTS`) | `kokoro:af_heart` | domyślny głos, `kokoro:<nazwa>` lub `piper:<nazwa>` |
| `AI_TUTOR_FALLBACK_VOICE` (`AI_TUTOR_FALLBACK_TTS`) | `en_US-lessac-medium` | głos Piper używany, gdy domyślny nie jest zainstalowany (nazwa albo `piper:<nazwa>`). Domyślny ma licencję **tylko do badań**: w pełni swobodna konfiguracja w [THIRD_PARTY_NOTICES](THIRD_PARTY_NOTICES.md) (`scripts/setup.sh --fallback-voice en_GB-alba-medium`) |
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
Szczegóły i tekst atrybucji: [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).

### Opcjonalnie: projekt kontekstowy tylko do odczytu

Ustaw `AI_TUTOR_CONTEXT_DIR=/sciezka/do/folderu` w `.env` (folder z CV, notatkami do rozmów, dziennikiem nauki ... ; ścieżka bez spacji) i uruchom
`.venv/bin/python -m ai_tutor.agent_policy install` (albo `scripts/setup.sh --context-dir /sciezka/do/folderu`). Wtedy lektor może ten folder **czytać**
(nigdy zapisywać), tryb **Interview** korzysta z Twoich plików CV/przygotowania, jeśli istnieją, a na stronie pojawia się **What's new in my project?**.
Reguły uprawnień są generowane ze ścieżki - tryb tylko-do-odczytu wymusza polityka uprawnień OpenCode, nie tylko prompt ([bezpieczeństwo](docs/security.md)).
Bez tej zmiennej nie ma żadnego prawa odczytu i model nie zobaczy niczego Twojego poza tym, co powiesz.

---

## 4. Rozwiązywanie problemów (skrót)

Najpierw uruchom `.venv/bin/python -m ai_tutor --check`. Pełna tabela: [docs/troubleshooting.md](docs/troubleshooting.md) (po angielsku).

* **Brak pytania o mikrofon** -> nie jesteś na linku `https://...ts.net` (zwykłe `http://` nie ma dostępu do mikrofonu) albo uprawnienie mikrofonu dla strony/Chrome jest zablokowane.
* **401 / okienko logowania** -> token został zmieniony albo ciasteczko wygasło: `scripts/show-link.sh --base-url https://...` i otwórz cały link ponownie.
* **Brak odpowiedzi** -> OpenCode niezalogowany / brak dostawcy `claude-agent` / agent niezainstalowany: spróbuj `opencode run --model claude-agent/sonnet "hi"`, potem `python -m ai_tutor --check`.
* **Wolna pierwsza tura** -> modele ładują się przy pierwszym użyciu (serwer ładuje je zawczasu przy starcie); kolejne tury to ok. 5 s do pierwszego dźwięku.
* **Moja fraza końcowa nie jest rozpoznawana** -> spójrz na przerywaną bańkę: pokazuje, co usłyszał Whisper. `small.en` może przekręcić krótką frazę przy Twoim akcencie; wybierz dłuższą, wyraźniejszą frazę (`AI_TUTOR_END_PHRASE=I have finished my turn now`), dotknij **Send** albo poczekaj na 10 s limit czasu. Szczegóły: [troubleshooting](docs/troubleshooting.md#my-end-phrase-is-not-recognised).
* **Słowa nierozpoznane** -> model mowy jest wyłącznie angielski (`small.en`); **polskie słowa są rozpoznawane słabo** (wychodzą jako angielsko brzmiące domysły).
* **Rozmowa urywa się po zablokowaniu ekranu** -> trzymaj ekran włączony; Chrome/Tailscale: bateria „Bez ograniczeń”.

## 5. Bezpieczeństwo (skrót)

* Nasłuchuje **tylko na 127.0.0.1**; każda ścieżka wymaga **tokenu** (fragment URL -> ciasteczko HttpOnly SameSite=Strict); limity żądań i rozmiarów; model z listy dozwolonych.
* Udostępnianie wyłącznie przez **`tailscale serve`** (tylko tailnet). **Nigdy `tailscale funnel`.** Ustaw `AI_TUTOR_PUBLIC_HOST=<maszyna>.<tailnet>.ts.net`, żeby serwer odpowiadał tylko pod tą nazwą (i na localhost).
* `requirements.txt` ma **przypięte hashe** i jest instalowany z `--require-hashes`; nietypowe pakiety (`httpx2`, `httpcore2`) opisuje [docs/security.md](docs/security.md#supply-chain).
* `scripts/show-link.sh --rotate-token` unieważnia od razu wszystkie linki i ciasteczka (działający serwer zauważa zmianę natychmiast).
* Agent jest tylko do odczytu z mocy polityki uprawnień; brak projektu kontekstowego = nic do odczytania. Link zawiera token - traktuj go jak hasło.
* Pełny model i lista kontrolna: [docs/security.md](docs/security.md).

## 6. Testy

```bash
.venv/bin/python -m unittest discover -s tests            # ok. 146 testów, ok. 20 s; testy z prawdziwymi silnikami pomijają się bez modeli
.venv/bin/python -m unittest tests/test_server.py -v      # jeden plik
# przeciw działającemu serwerowi, prawdziwy agent, jedna tura modelu (zużywa turę subskrypcji):
AI_TUTOR_PORT=8766 AI_TUTOR_STATE_DIR=/tmp/tutor-test .venv/bin/python -m ai_tutor &
AI_TUTOR_STATE_DIR=/tmp/tutor-test .venv/bin/python tests/e2e_voice_call.py "Yesterday I goed to the park." 8766
# Chromium bez interfejsu z fałszywym mikrofonem (potrzebne: pip install playwright && playwright install chromium):
AI_TUTOR_PORT=8766 AI_TUTOR_STATE_DIR=/tmp/tutor-test python3 tests/e2e_browser.py    # test dymny: tura kończy się limitem ciszy, więc uruchom serwer z AI_TUTOR_END_TIMEOUT_MS=3000
# scenariusze frazy końcowej na prawdziwej stronie (pause / midphrase / timeout / button / clear); dla 'timeout' uruchom serwer z AI_TUTOR_END_TIMEOUT_MS=4000:
AI_TUTOR_PORT=8766 AI_TUTOR_STATE_DIR=/tmp/tutor-test python3 tests/e2e_browser_phrase.py pause
node tests/turn_logic_test.js                              # dopasowanie frazy + akumulator segmentów (uruchamiany też w pakiecie)
.venv/bin/python tests/bench_models.py --limit 3          # szybki test Sonnet vs Haiku
```
Testy jednostkowe uruchamiają prawdziwy serwer z atrapami silników (uwierzytelnianie, limity, strumieniowanie, przerwanie po rozłączeniu), prawdziwe
Whisper/ffmpeg/TTS na nagraniach WebM/Opus i MP4/AAC, wygenerowane reguły uprawnień agenta (dozwolone i zabronione polecenia/ścieżki), prompty,
konfigurację, pobieranie modeli z sumami kontrolnymi oraz punkty końcowe frazy końcowej (`/api/segment`, `/api/text-turn`, filtr halucynacji) oraz JavaScript przeglądarki (VAD, parser, dopasowanie frazy) pod `node`, jeśli jest zainstalowany.

## 7. Znane ograniczenia (uczciwa lista)

* **Fraza końcowa zależy od tego, czy Whisper ją usłyszy.** Sprawdzona na mowie syntetycznej w Chromium bez interfejsu, nie z prawdziwym akcentem ani mikrofonem. Jeśli bywa gubiona: dłuższa fraza, **Send** albo limit 10 s (patrz "Jak zakończyć swoją wypowiedź").
* **Nie testowano na prawdziwym telefonie.** Sprawdzono: Chromium bez interfejsu z fałszywym mikrofonem (logowanie przez fragment, rozmowa, VAD,
  wysyłanie, strumieniowanie, odtwarzanie, wyciszenie, rozłączenie) oraz serwer i agenta od początku do końca. Nazwy menu baterii w Redmi/Xiaomi, Mi Browser, ograniczenia
  MIUI/HyperOS w tle, zestawy Bluetooth i echo w prawdziwym pokoju - **niesprawdzone**.
* **iOS / Safari nie był testowany.** Kod przyjmuje MP4/AAC i ma obejścia dla iOS (odblokowanie dźwięku, osobny schowek ciasteczek aplikacji z ekranu głównego -> wklej link
  w okienko logowania), ale nigdy nie uruchomiono go na iPhonie.
* **Przerywanie lektora głosem („Let me interrupt the tutor”) nie było testowane na prawdziwym sprzęcie**, a bez słuchawek lektor słyszy sam siebie; pierwsze ~0,3 s przerywającej wypowiedzi ginie.
* Tylko angielski: Whisper `small.en` rozumie wyłącznie angielski; polskie słowa są źle rozpoznawane; odpowiedzi z polskimi znakami są pokazywane, ale nie czytane.
* System turowy, nie pełny dupleks: słucha, myśli, mówi. Pierwszy dźwięk ok. 5 s po zakończeniu Twojej wypowiedzi (Sonnet, 4 rdzenie CPU).
* Długie odpowiedzi: czytane jest tylko pierwsze ~800 znaków (reszta jako tekst).
* Przetestowano tylko Python 3.10 na Linux x86_64 (WSL2 Ubuntu) i OpenCode 2.4.5; zapasowa ścieżka pip w `setup.sh` była sprawdzona tylko do `pip install -r requirements.txt` w środowisku zrobionym przez uv (na maszynie testowej brak `python3-venv`).
* Pomysł z Harmonogramem zadań Windows i przekazywanie portów WSL w trybie NAT są **niesprawdzone**; `tailscale serve` zweryfikowano na Windows z siecią „mirrored” w WSL (Tailscale 1.84.2).
* Jednostka systemd została wygenerowana i przeczytana pod kątem składni, ale `systemctl --user enable --now` nie było wykonane na maszynie budującej (zob. [troubleshooting](docs/troubleshooting.md)).
* Jedna rozmowa (jedna sesja OpenCode) naraz, jedna tura naraz, jeden użytkownik.
* Zapasowy głos Piper `en_US-lessac-medium` pochodzi z danych **tylko do badań** - zob. [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).

## 8. Licencja

**MIT** - Copyright (c) 2026 Michał Heleniak. Każdy może używać, kopiować, modyfikować, łączyć, publikować, rozpowszechniać, sublicencjonować i sprzedawać to oprogramowanie, także
komercyjnie, za darmo; jest dostarczane **bez gwarancji** (zob. [LICENSE](LICENSE)).

Oprogramowanie i modele, które ai-tutor *instaluje* (nie dołącza ich), zachowują własne licencje: faster-whisper, wagi Whisper, onnxruntime,
kokoro-onnx (MIT), wagi Kokoro (Apache-2.0), **piper-tts, phonemizer, espeak-ng i dołączony ffmpeg (GPL)** oraz głosy Piper (domyślny
`en_US-lessac-medium` ma ograniczenie do zastosowań badawczych; `alba` to CC BY 4.0; `cori` to domena publiczna). Przeczytaj [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) przed
rozpowszechnianiem środowiska lub użyciem projektu komercyjnie.
