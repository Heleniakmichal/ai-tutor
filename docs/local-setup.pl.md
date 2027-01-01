# Instalacja lokalna: komputer i telefon

[README po polsku](../README.pl.md) · English: [local-setup.md](local-setup.md)

Lektor na jednym komputerze (Linux albo Windows z WSL2), dostępny z telefonu z Androidem przez Tailscale. Używa **domyślnego backendu, OpenCode**, z subskrypcją Claude. Bez OpenCode: [backend Claude API](configuration.pl.md#backend-claude-api-ai_tutor_agentapi) i `scripts/setup.sh --skip-agent`. Publiczny serwer to inna instalacja: [operations](operations.md#the-public-server) (po angielsku).

Dalej: [korzystanie z aplikacji](using-the-app.pl.md) · [konfiguracja](configuration.pl.md) · [obsługa](operations.pl.md)

## Czego potrzebujesz (lista kontrolna)

### Na komputerze (Linux albo Windows z WSL2 Ubuntu - z włączonym systemd)

- [ ] **Python 3.10+** - rozwijane na **3.10.12** (publiczny serwer i worker głosowy działają na 3.12; inne wersje nie były testowane; wersje w `requirements.txt` powstały na 3.10, Linux x86_64)
- [ ] **[uv](https://docs.astral.sh/uv/)** (zalecany; `curl -LsSf https://astral.sh/uv/install.sh | sh`) - *albo* `python3 -m venv` + pip (na Ubuntu: `sudo apt install python3-venv`)
- [ ] **git**
- [ ] **OpenCode V2** (przetestowany: **2.4.5**, `opencode --version`), zalogowany **subskrypcją Claude** przez dostawcę **`claude-agent`**
      (`opencode auth login` -> *Claude Agent*; sprawdź: `opencode auth list` i `opencode models | grep claude-agent`).
      Instalacja przez npm: `npm install -g @opencode/cli` -> potrzebny **Node.js** (użyto v22; najwygodniej przez [nvm](https://github.com/nvm-sh/nvm)). Inne sposoby: https://opencode.ai/docs
      Program sam znajduje `opencode`, także gdy powłoka nie załadowała nvm - zob. [Gdzie program szuka `opencode`](configuration.pl.md#gdzie-program-szuka-opencode).
- [ ] **Dysk:** zajętych będzie ok. **1,6 GB** (zmierzone: środowisko wirtualne 0,65 GB + modele 0,97 GB: Whisper 0,46, Kokoro 0,34, Piper 0,06, rozpoznawanie w przeglądarce 0,14); podczas instalacji miej **~3 GB wolnego** (pliki tymczasowe, cache pakietów). Dodatkowe głosy Piper: +60..115 MB każdy.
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

## Instalacja (do skopiowania)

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

> **Nigdy nie używaj `tailscale funnel`.** Opublikowałoby to aplikację w publicznym internecie. Szczegóły: [bezpieczeństwo](security.md), [Tailscale](tailscale-serve.md).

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
3. Dotknij **Call**, zezwól na mikrofon i zacznij mówić. **Turę kończysz słowami "that's over for now"** ([jak kończyć turę](using-the-app.pl.md#jak-zakończyć-swoją-wypowiedź-fraza-końcowa)). Kółko pokazuje: *Listening -> Hearing you -> Thinking -> mówi*.
   Jeśli wstążki stoją w miejscu, urządzenie prosi o ograniczenie ruchu (na Androidzie: *Usuń animacje*): **Options** ->
   **Voice animation** włącza je mimo to albo zostawia nieruchomy obraz; wybór jest zapamiętany w tej przeglądarce.
   Opcjonalnie: menu Chrome -> **Dodaj do ekranu głównego**. **Hang up** kończy rozmowę; **Mute** wycisza mikrofon.

## Praca ciągła

* **Linux:** `scripts/install-service.sh` + `sudo loginctl enable-linger $USER` utrzymuje usługę bez logowania.
* **WSL2:** usługa działa, dopóki działa dystrybucja WSL. WSL **nie** startuje razem z Windows i zatrzymuje się, gdy jest bezczynne. *Pomysł
  niesprawdzony:* zadanie w Harmonogramie zadań Windows „Przy logowaniu” uruchamiające `wsl.exe -d Ubuntu --exec /bin/sh -c "sleep infinity"` utrzymuje
  dystrybucję (a z nią usługi użytkownika systemd). Dostosuj nazwę dystrybucji; tego nie dało się przetestować.

## Bezpieczeństwo (skrót)

* Nasłuchuje **tylko na 127.0.0.1**; każda ścieżka wymaga **tokenu** (fragment URL -> ciasteczko HttpOnly SameSite=Lax); limity żądań i rozmiarów; model z listy dozwolonych.
* W tej instalacji udostępnianie wyłącznie przez **`tailscale serve`** (tylko tailnet). **Nigdy `tailscale funnel`.** Ustaw `AI_TUTOR_PUBLIC_HOST=<maszyna>.<tailnet>.ts.net`, żeby serwer odpowiadał tylko pod tą nazwą (i na localhost).
* `requirements.txt` ma **przypięte hashe** i jest instalowany z `--require-hashes`; nietypowe pakiety (`httpx2`, `httpcore2`) opisuje [docs/security.md](security.md#supply-chain).
* `scripts/show-link.sh --rotate-token` unieważnia od razu wszystkie linki i ciasteczka (działający serwer zauważa zmianę natychmiast).
* **Logowanie hasłem (opcjonalne):** `scripts/set-password.sh` zapisuje tylko solony hash **scrypt** (`state/voice-call-password`,
  chmod 600); żadnego plaintextu, nic w `.env`. Błędne próby są ograniczane rosnącą blokadą (5 z rzędu -> 30 s, potem podwajane do 15 min),
  a jednocześnie liczą się najwyżej 2 hashe; **link z tokenem** działa nawet w trakcie blokady hasła, więc nie zablokujesz sobie dostępu.
  Zmiana lub usunięcie hasła wylogowuje wszystkie przeglądarki. Hasło jest słabsze od 43-znakowego tokenu, więc ochroną jest:
  dostęp tylko z tailnetu + długa fraza + limit prób. Nigdy nie łącz krótkiego hasła z `tailscale funnel`.
* Agent jest tylko do odczytu z mocy polityki uprawnień; brak projektu kontekstowego = nic do odczytania. Link zawiera token - traktuj go jak hasło.
* Pełny model i lista kontrolna: [docs/security.md](security.md).
