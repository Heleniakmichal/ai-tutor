# ai-tutor

**Anglojęzyczny lektor głosowy, do którego dzwonisz z telefonu.** Otwierasz prywatną stronę na telefonie z Androidem, dotykasz **Call**
i rozmawiasz; lektor odpowiada głosem, delikatnie poprawia Twoje błędy i pamięta rozmowę. Wszystko działa na Twoim własnym komputerze:

* rozpoznawanie mowy: **Moonshine base** w przeglądarce telefonu (jednorazowe pobranie ok. 143 MB, dźwięk zostaje na urządzeniu); **faster-whisper** (`small.en`, procesor) na komputerze, gdy telefon jest za słaby lub jeszcze niegotowy,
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
modelu (przez OpenCode) trafia wyłącznie *tekst* tego, co powiedziałaś/powiedziałeś, oraz tekst odpowiedzi lektora. Widoczny czat
zostaje w przeglądarce ([odświeżenie](#odświeżenie-strony-i-nowa-rozmowa)), a sama rozmowa w historii OpenCode na Twoim komputerze
(z [backendem Claude API](#backend-claude-api-ai_tutor_agentapi) tekst idzie prosto do Anthropic, a historia jest prywatnym
plikiem serwera albo, [jeśli to skonfigurujesz i się zgodzisz](#zapisane-rozmowy-i-notatki-backend-api-z-postgresem), wierszami
w Twojej bazie Postgres). Bez analityki, bez zasobów z CDN.

Więcej: [architektura](docs/architecture.md) · [model bezpieczeństwa](docs/security.md) · [szczegóły Tailscale](docs/tailscale-serve.md) ·
[obsługa: start / restart / stop](#obsługa-start-restart-stop) · [rozwiązywanie problemów](docs/troubleshooting.md) · [benchmark (Sonnet vs Haiku)](docs/benchmark.md) · [licencje składników](THIRD_PARTY_NOTICES.md)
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
      Program sam znajduje `opencode`, także gdy powłoka nie załadowała nvm - zob. [Gdzie program szuka `opencode`](#gdzie-program-szuka-opencode).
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
- [ ] Przeglądarki na Androidzie zwykle wyciszają mikrofon po wygaszeniu ekranu: do kieszeni lub na stół użyj przycisku **Lock screen** (czarny, zablokowany ekran; odblokowanie: przytrzymaj kółko na środku ok. 1,5 s) zamiast przycisku zasilania. Jeśli mikrofon zamilknie przy ukrytej stronie, aplikacja powie o tym po angielsku (**Pauza** w powiadomieniu rozłącza)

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

`AI_TUTOR_PUBLIC_HOST` (nazwa, którą otwierasz na telefonie, np. `my-pc.tail1234.ts.net`) jest wypełniany
automatycznie z `tailscale status --json`; jeśli CLI nie ma tam, gdzie uruchamiasz setup, podaj `--public-host`.
Z ustawioną wartością serwowane są tylko ta nazwa i localhost (inny nagłówek `Host` dostaje **421**). Placeholder
`<machine>.<tailnet>.ts.net` jest usuwany przez setup, a `--check` ostrzega, gdy wartość nie jest poprawną nazwą hosta.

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
# 4b. (zalecane) hasło, które wygodnie wpiszesz na telefonie - prywatny link dalej działa jako zapas
scripts/set-password.sh                   # pyta dwa razy, nic nie jest pokazywane; 12+ znaków, najlepiej fraza z 3-4 słów
#    zmiana: uruchom ponownie (wylogowuje wszystkie przeglądarki)   usunięcie: scripts/set-password.sh --clear
#    hasło jest zapisane tylko jako solony hash scrypt w state/ (chmod 600), nigdy w .env i nigdy nie jest wypisywane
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

> Jeśli ustawisz hasło (krok 4b), możesz też po prostu otworzyć `https://<maszyna>.<tailnet>.ts.net/` bez tokenu i zalogować się
> hasłem - wygodniejsze na nowym urządzeniu. Oba sposoby dają tę samą sesję.

1. Wyślij link na telefon prywatnie (notatka do siebie, menedżer haseł, `tailscale file cp`).
2. Otwórz go **raz** w **Chrome** przy włączonym Tailscale. Token po `#t=` nigdy nie jest wysyłany na serwer: strona wymienia go na
   bezpieczne ciasteczko (ważne 90 dni) i usuwa z paska adresu. Robi się to raz na przeglądarkę. Strona najpierw informuje o pobraniu
   rozpoznawania mowy (ok. 143 MB) - dotknij **Continue**.
3. Dotknij **Call**, zezwól na mikrofon i zacznij mówić. **Turę kończysz słowami "that's over for now"** (patrz niżej). Kółko pokazuje: *Listening -> Hearing you -> Thinking -> mówi*.
   Jeśli wstążki stoją w miejscu, urządzenie prosi o ograniczenie ruchu (na Androidzie: *Usuń animacje*): **Options** ->
   **Voice animation** włącza je mimo to albo zostawia nieruchomy obraz; wybór jest zapamiętany w tej przeglądarce.
   Opcjonalnie: menu Chrome -> **Dodaj do ekranu głównego**. **Hang up** kończy rozmowę; **Mute** wycisza mikrofon.

### Opcje na stronie

| Element | Co robi |
|---|---|
| **Mode** | **Chat** (bez poprawek) · **Tutor** (domyślnie: powtarza Twoje zdanie poprawnie + najwyżej jedna krótka wskazówka) · **Strict** („Better: ...” przy każdym błędzie) · **Interview** (ćwiczenie rozmowy o pracę; korzysta z Twoich plików CV/przygotowania, jeśli ustawiono projekt kontekstowy, inaczej zaczyna od prośby o krótkie przedstawienie się) |
| **Model** | **Sonnet** (domyślny) albo **Haiku**. Jedna sesja OpenCode obsługuje oba, więc zmiana w trakcie rozmowy zachowuje historię. Sonnet zostaje domyślny: w benchmarku pierwszy tekst pojawiał się ok. 1,5 s wcześniej, a pierwszy dźwięk ok. 0,9 s wcześniej ([benchmark](docs/benchmark.md)) |
| **Effort** | wysiłek rozumowania modelu: **Default** (bez wariantu) · **Low** · **Medium** · **High**; zapamiętywany w przeglądarce, widoczny w podpisie odpowiedzi (*Al · Sonnet · low*) i w linii stanu. Niższy wysiłek zwykle skraca czas do pierwszego tekstu; wypróbuj i zobacz, co Ci odpowiada (nie ma jeszcze zmierzonych liczb). Technicznie to *wariant* modelu w OpenCode: `--model claude-agent/sonnet#low` ([dokumentacja](https://opencode.ai/docs/models/), *Variants*). `xhigh` / `max` celowo nie są oferowane |
| **End phrase** | fraza wysyłająca Twoją turę (patrz wyżej); puste = `AI_TUTOR_END_PHRASE` serwera |
| **Restart server** | restartuje serwer na komputerze (okno potwierdzenia; ok. 20 s; tylko usługa systemd). Patrz [Obsługa](#obsługa-start-restart-stop) |
| **Send** / **Clear** | widoczne, gdy coś czeka na wysłanie: wyślij od razu / wyrzuć |
| **Voice** | zainstalowane głosy Kokoro/Piper (domyślnie `kokoro:af_heart`); zapamiętywane w przeglądarce |
| **Szybkość** | po stronie serwera: `AI_TUTOR_SPEED` (domyślnie 0,95; 1,0 = ustawienie modelu) |
| **Let me interrupt the tutor** | przerwanie lektora głosem (używaj słuchawek; domyślnie wyłączone; eksperymentalne) |
| **New conversation** | najpierw pyta, potem usuwa wiadomości ze strony i zaczyna nową sesję OpenCode ([odświeżenie](#odświeżenie-strony-i-nowa-rozmowa)). Z [zapisanymi rozmowami](#zapisane-rozmowy-i-notatki-backend-api-z-postgresem) o nic nie pyta: poprzednia zostaje |
| **Chats** (góra strony) | tylko z bazą: zapisane rozmowy (otwórz, kontynuuj, usuń, usuń wszystkie, nowa) |
| **Sign out** | najpierw pyta, potem wylogowuje tę przeglądarkę, usuwa zapisane wiadomości i kończy rozmowę po stronie lektora |
| **What's new in my project?** | widoczny tylko z projektem kontekstowym: lektor zagląda do folderu i streszcza ostatnie zmiany |

### Odświeżenie strony i nowa rozmowa

Odświeżenie strony albo zamknięcie i ponowne otwarcie zainstalowanej aplikacji zachowuje rozmowę: wiadomości wracają,
a lektor nadal je pamięta. Nic nie jest wysyłane ani czytane ponownie.

* **Wiadomości** są zapisane tylko w tej przeglądarce (`localStorage`, najnowsze 200, ok. 100 tys. znaków), bez szyfrowania:
  kto ma odblokowany telefon, może je przeczytać. Gdy pamięć przeglądarki jest zablokowana albo pełna, aplikacja działa
  jak dawniej, a po odświeżeniu strona jest pusta.
* **Pamięć lektora** to sesja OpenCode na komputerze. Trwa po odświeżeniu i po restarcie serwera. Gdy nie da się jej
  kontynuować (sesję usunięto z OpenCode, zmienił się folder kontekstu, **New conversation** na innym urządzeniu), na czacie
  pojawia się informacja, że wiadomości powyżej nie są już pamiętane.
* **New conversation** i **Sign out** usuwają wiadomości. Robi to też strona logowania (logowanie wygasło, zmieniono hasło
  albo token). Inny użytkownik tailnetu logujący się w tej samej przeglądarce nie dostaje ani wiadomości, ani pamięci
  lektora o nich. Dwie osoby z jednym hasłem i jedną przeglądarką rozróżni tylko **Sign out**.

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

## Obsługa: start, restart, stop

Usługa zainstalowana przez `scripts/install-service.sh` to **użytkownikowa** jednostka systemd **`ai-tutor.service`** (`--name` zmienia nazwę),
nasłuchująca na `127.0.0.1:8765` (`AI_TUTOR_PORT`). Poniżej zamień `ai-tutor` / `8765`, jeśli wybrano inne wartości. Szczegóły: [docs/operations.md](docs/operations.md) (po angielsku).

### Z komputera

```bash
systemctl --user status ai-tutor        # działa? (także: systemctl --user is-active ai-tutor)
systemctl --user restart ai-tutor       # restart (po zmianie .env albo aktualizacji kodu)
systemctl --user stop ai-tutor          # stop
systemctl --user start ai-tutor         # start
systemctl --user enable ai-tutor        # uruchamiaj automatycznie po zalogowaniu (install-service.sh to robi)
systemctl --user disable ai-tutor       # nie uruchamiaj po zalogowaniu (z --now zatrzyma też działającą kopię)
```

* **Nie zainstalowano jako usługi?** Serwer działa w terminalu (`.venv/bin/python -m ai_tutor`): **Ctrl+C** go zatrzymuje, to samo polecenie uruchamia go ponownie. (Przycisk Restart na stronie odpowie wtedy 409.)
* **Logi:** `journalctl --user -u ai-tutor -f` (usługa) albo terminal (uruchomienie na pierwszym planie). W `state/` nie ma pliku z logiem (jest tam tylko token i id sesji). Tylko liczby, nigdy transkrypcje ani token.
* **Sprawdzenie, czy żyje:** `curl -s -o /dev/null -w '%{http_code}\n' http://127.0.0.1:8765/` -> **`401` znaczy: działa** (żąda tokenu); `000` = nic nie nasłuchuje.
* **Nowy link na telefon:** `scripts/show-link.sh --base-url https://<komputer>.<tailnet>.ts.net` (albo `--auto`). `scripts/show-link.sh --rotate-token` unieważnia **wszystkie** stare linki i ciasteczka; restart niepotrzebny.
* **Dostęp z telefonu wył. / wł.** (na poziomie sieci, na maszynie, na której działa Tailscale; przy WSL2 to Windows): `tailscale serve --https=443 off` / `tailscale serve --bg 8765`. Serwer działa dalej; `tailscale serve status` pokazuje, co jest opublikowane.
* **Po restarcie odczekaj ok. 20 s:** najpierw ładują się Whisper i Kokoro (port odpowiada wcześniej, ale pierwsza tura jest do tego czasu wolna).
* **Windows + WSL2:** po restarcie Windows WSL **nie** działa, więc nie działa też usługa: otwórz terminal Ubuntu (albo `wsl -d <dystrybucja>`) i nie zamykaj; patrz „Praca ciągła”.

### Z telefonu

1. **Przycisk Restart na stronie (zalecane):** **Options** -> **Restart server** -> potwierdź. Przerywa trwającą rozmowę, pokazuje *Restarting... (about 20 s)* i przeładowuje stronę, gdy serwer znów odpowiada. Działa tylko wtedy, gdy serwer jest usługą systemd (inaczej HTTP 409 z komunikatem).
   **Przycisku Stop celowo nie ma:** zatrzymanego serwera nie da się uruchomić ze strony, którą sam serwuje.
2. **Z aplikacji mobilnej OpenCode:** otwórz sesję agenta, który ma **dostęp do powłoki na tym komputerze**, i wyślij zwykłą wiadomość; agent wykona powyższe polecenia `systemctl --user` i odpowie.

   | English | Polski |
   |---|---|
   | *Restart the ai-tutor voice server* | *Zrestartuj serwer głosowy ai-tutor* |
   | *Show the status of the ai-tutor voice server* | *Pokaż status serwera głosowego ai-tutor* |
   | *Start the ai-tutor voice server* | *Uruchom serwer głosowy ai-tutor* |
   | *Stop the ai-tutor voice server* | *Zatrzymaj serwer głosowy ai-tutor* |

   **Zatrzymanie z telefonu wyłącza stronę rozmowy**, dopóki nie poprosisz agenta (albo komputera) o ponowne uruchomienie: wybieraj **Restart**.
   Potrzebny jest agent, któremu **wolno** uruchamiać te polecenia; własny, tylko-do-odczytu agent lektora (`ai-tutor-voice`) celowo nie może i nie powinien.
3. **Awaryjnie:** wyłącz **Tailscale na telefonie** (przełącznik VPN w aplikacji). Zgubiony telefon: dodatkowo `scripts/show-link.sh --rotate-token`.

### Szybkie naprawy

| Objaw | Przyczyna -> co zrobić |
|---|---|
| Okienko logowania / strona **401** | token zmieniony albo ciasteczko wygasło -> `scripts/show-link.sh --base-url https://...`, otwórz cały link raz |
| Wisi na **Thinking...** | uruchomienie agenta się zawiesiło -> **Restart server** (albo `systemctl --user restart ai-tutor`); tura sama się przerywa po 150 s |
| **Brak dźwięku** | głośność / tryb cichy telefonu; rozpocznij rozmowę dotknięciem; `python -m ai_tutor --check` pokaże zainstalowane głosy; odpowiedzi nieangielskie albo dłuższe niż ok. 800 znaków są tylko tekstem |
| **502 / Bad Gateway** z `tailscale serve` | serwer nie działa -> `systemctl --user start ai-tutor`, poczekaj ok. 20 s |
| `Address already in use` / usługa restartuje się co 5 s | **druga kopia działa na tym samym porcie** (zwykle uruchomiona ręcznie obok usługi) -> `ss -ltnp \| grep 8765`, zatrzymaj nadmiarową kopię, potem `systemctl --user restart ai-tutor` |
| Po restarcie Windows nic nie działa | WSL nie działa -> uruchom dystrybucję (patrz wyżej) |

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

### Backend Claude API (`AI_TUTOR_AGENT=api`)

Zamiast OpenCode serwer może sam wołać Claude API ([ADR 0005](docs/adr/0005-claude-api-directly.md)). Domyślnie nadal działa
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

### Gdzie program szuka `opencode`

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

### Ścieżki w `.env`

Pisz pełne ścieżki, `~/...` lub `$HOME/...` (tylko istniejące zmienne środowiskowe). `~nazwa/...` to **katalog domowy innego użytkownika**
(`~Projects/cv` to literówka za `~/Projects/cv`): program zatrzymuje się z jedną linijką, np.
`AI_TUTOR_CONTEXT_DIR is not a usable path ('~Projects/cv'): '~Projects' means the home of a user called 'Projects', and there is no such user. Did you mean '~/Projects/cv'?`
(`python -m ai_tutor --check` pokazuje to jako wiersz `FAIL` i wykonuje pozostałe testy). Nic nie jest zgadywane, a błędne
`AI_TUTOR_CONTEXT_DIR` nigdy po cichu nie wyłącza projektu kontekstowego tylko do odczytu.

### Opcjonalnie: projekt kontekstowy tylko do odczytu

Ustaw `AI_TUTOR_CONTEXT_DIR=/sciezka/do/folderu` (albo `~/sciezka/do/folderu`) w `.env` (folder z CV, notatkami do rozmów, dziennikiem nauki ... ; ścieżka bez spacji) i uruchom
`.venv/bin/python -m ai_tutor.agent_policy install` (albo `scripts/setup.sh --context-dir /sciezka/do/folderu`). Wtedy lektor może ten folder **czytać**
(nigdy zapisywać), tryb **Interview** korzysta z Twoich plików CV/przygotowania, jeśli istnieją, a na stronie pojawia się **What's new in my project?**.
Reguły uprawnień są generowane ze ścieżki - tryb tylko-do-odczytu wymusza polityka uprawnień OpenCode, nie tylko prompt ([bezpieczeństwo](docs/security.md)).
Bez tej zmiennej nie ma żadnego prawa odczytu i model nie zobaczy niczego Twojego poza tym, co powiesz.

---

### Zapisane rozmowy i notatki (backend `api` z Postgresem)

Opcjonalnie ([ADR 0006](docs/adr/0006-conversations-and-notes-in-postgres.md)). Wiele zapisanych rozmów, te same na każdym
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

## 4. Rozwiązywanie problemów (skrót)

Najpierw uruchom `.venv/bin/python -m ai_tutor --check`. Pełna tabela: [docs/troubleshooting.md](docs/troubleshooting.md) (po angielsku).

* **Brak pytania o mikrofon** -> nie jesteś na linku `https://...ts.net` (zwykłe `http://` nie ma dostępu do mikrofonu) albo uprawnienie mikrofonu dla strony/Chrome jest zablokowane.
* **401 / okienko logowania** -> token został zmieniony albo ciasteczko wygasło: `scripts/show-link.sh --base-url https://...` i otwórz cały link ponownie.
* **Brak odpowiedzi** -> OpenCode niezalogowany / brak dostawcy `claude-agent` / agent niezainstalowany: spróbuj `opencode run --model claude-agent/sonnet "hi"`, potem `python -m ai_tutor --check`.
* **Wolna pierwsza tura** -> modele ładują się przy pierwszym użyciu (serwer ładuje je zawczasu przy starcie); kolejne tury to ok. 5 s do pierwszego dźwięku.
* **Moja fraza końcowa nie jest rozpoznawana** -> spójrz na przerywaną bańkę: pokazuje, co usłyszał Whisper. `small.en` może przekręcić krótką frazę przy Twoim akcencie; wybierz dłuższą, wyraźniejszą frazę (`AI_TUTOR_END_PHRASE=I have finished my turn now`), dotknij **Send** albo poczekaj na 10 s limit czasu. Szczegóły: [troubleshooting](docs/troubleshooting.md#my-end-phrase-is-not-recognised).
* **Słowa nierozpoznane** -> model mowy jest wyłącznie angielski (`small.en`); **polskie słowa są rozpoznawane słabo** (wychodzą jako angielsko brzmiące domysły).
* **Rozmowa urywa się po zablokowaniu ekranu** -> użyj przycisku **Lock screen** zamiast przycisku zasilania; dla Chrome/Tailscale ustaw też baterię „Bez ograniczeń”. W logu serwera widać, co się działo: `journalctl --user -u ai-tutor | grep 'call visibility'`.
* **Wisi na „Thinking...” / 502 / nic nie odpowiada** -> patrz [Obsługa](#obsługa-start-restart-stop) (przycisk Restart, `systemctl --user restart ai-tutor`).

## 5. Bezpieczeństwo (skrót)

* Nasłuchuje **tylko na 127.0.0.1**; każda ścieżka wymaga **tokenu** (fragment URL -> ciasteczko HttpOnly SameSite=Lax); limity żądań i rozmiarów; model z listy dozwolonych.
* Udostępnianie wyłącznie przez **`tailscale serve`** (tylko tailnet). **Nigdy `tailscale funnel`.** Ustaw `AI_TUTOR_PUBLIC_HOST=<maszyna>.<tailnet>.ts.net`, żeby serwer odpowiadał tylko pod tą nazwą (i na localhost).
* `requirements.txt` ma **przypięte hashe** i jest instalowany z `--require-hashes`; nietypowe pakiety (`httpx2`, `httpcore2`) opisuje [docs/security.md](docs/security.md#supply-chain).
* `scripts/show-link.sh --rotate-token` unieważnia od razu wszystkie linki i ciasteczka (działający serwer zauważa zmianę natychmiast).
* **Logowanie hasłem (opcjonalne):** `scripts/set-password.sh` zapisuje tylko solony hash **scrypt** (`state/voice-call-password`,
  chmod 600); żadnego plaintextu, nic w `.env`. Błędne próby są ograniczane rosnącą blokadą (5 z rzędu -> 30 s, potem podwajane do 15 min),
  a jednocześnie liczą się najwyżej 2 hashe; **link z tokenem** działa nawet w trakcie blokady hasła, więc nie zablokujesz sobie dostępu.
  Zmiana lub usunięcie hasła wylogowuje wszystkie przeglądarki. Hasło jest słabsze od 43-znakowego tokenu, więc ochroną jest:
  dostęp tylko z tailnetu + długa fraza + limit prób. Nigdy nie łącz krótkiego hasła z `tailscale funnel`.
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
* Jedna rozmowa naraz, jedna tura naraz, jeden użytkownik.
* Zapasowy głos Piper `en_US-lessac-medium` pochodzi z danych **tylko do badań** - zob. [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).

## 8. Licencja

**MIT** - Copyright (c) 2026 Michał Heleniak. Każdy może używać, kopiować, modyfikować, łączyć, publikować, rozpowszechniać, sublicencjonować i sprzedawać to oprogramowanie, także
komercyjnie, za darmo; jest dostarczane **bez gwarancji** (zob. [LICENSE](LICENSE)).

Oprogramowanie i modele, które ai-tutor *instaluje* (nie dołącza ich), zachowują własne licencje: faster-whisper, wagi Whisper, onnxruntime,
kokoro-onnx (MIT), wagi Kokoro (Apache-2.0), **piper-tts, phonemizer, espeak-ng i dołączony ffmpeg (GPL)** oraz głosy Piper (domyślny
`en_US-lessac-medium` ma ograniczenie do zastosowań badawczych; `alba` to CC BY 4.0; `cori` to domena publiczna). Przeczytaj [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) przed
rozpowszechnianiem środowiska lub użyciem projektu komercyjnie.
