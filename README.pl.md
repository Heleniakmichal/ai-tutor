# ai-tutor

**Lektor głosowy do ćwiczenia mówienia po angielsku, używany w przeglądarce telefonu.** Mówisz, robisz tak długie pauzy, jak
potrzebujesz, żeby znaleźć słowo, i kończysz turę umówioną frazą. Lektor odpowiada na głos, delikatnie poprawia błędy i
pamięta rozmowę.

English version: [README.md](README.md)

To projekt osobisty, na tyle mały, że da się go przeczytać i uruchomić, a mierzy się z problemami prawdziwego produktu
głosowego:

* **Rozpoznawanie mowy działa w telefonie** (Moonshine w przeglądarce); serwer rozpoznaje tylko to, czego urządzenie nie może.
* **Synteza mowy jest hostowana samodzielnie i podzielona na dwie maszyny**: mały wynajęty serwer i komputer w domu, który
  łączy się na zewnątrz przez ograniczony odwrotny tunel SSH. Gdy jest wyłączony, wszystko robi serwer.
* **Publikacja bez otwierania portu**, przez Cloudflare Tunnel z Cloudflare Access z przodu.
* **Model jest wywoływany bezpośrednio**, ze strumieniowaniem, twardymi dziennymi limitami wydatków i jednym rekordem
  zużycia na każde żądanie.
* **Decyzje są spisane** jako [ADR](#decyzje-inżynierskie), z pomiarami, łącznie z
  [celem, którego projekt nie spełnia](#pomiary).

## Architektura (wdrożenie publiczne)

```mermaid
flowchart TB
    subgraph phone["Przeglądarka w telefonie"]
        page["Strona rozmowy: mikrofon, podział na tury, odtwarzanie"]
        stt["Rozpoznawanie mowy Moonshine, na urządzeniu"]
    end
    cf["Cloudflare Tunnel + Access<br/>(tu kończy się TLS)"]
    subgraph vps["VPS, 2 vCPU"]
        app["serwer ai-tutor, tylko loopback"]
        tts["synteza mowy Supertonic"]
        whisper["faster-whisper, rozpoznawanie zapasowe"]
        db[("Postgres: rozmowy, notatki, zużycie")]
    end
    claude["Claude API (Anthropic)"]
    subgraph home["Serwer domowy"]
        worker["worker syntezy Supertonic"]
    end
    page --- stt
    page <-->|"tekst w górę, dźwięk w dół"| cf
    cf <--> app
    app <-->|"tekst, strumieniowo"| claude
    app --- db
    app --- tts
    app -.-|"tylko gdy telefon nie może"| whisper
    worker -->|"otwiera odwrotny tunel SSH"| app
    app -->|"jedno zdanie"| worker
    worker -->|"jego dźwięk"| app
```

Odpowiedź jest czytana na głos, zanim powstanie w całości: każde gotowe zdanie trafia do tej maszyny, która wcześniej
dostarczy jego dźwięk, i jest odtwarzane po kolei. [Przebieg żądania i moduły](docs/architecture.md) (po angielsku).

Całość można też uruchomić na jednym komputerze, dostępnym z telefonu przez Tailscale, z głosami Kokoro lub Piper i z
Claude API albo agentem [OpenCode](https://opencode.ai) (tylko do odczytu dzięki polityce uprawnień) jako „mózgiem” lektora.

## Decyzje inżynierskie

| Decyzja | Dlaczego to ważne | Zapis (po angielsku) |
|---|---|---|
| Rozpoznawać mowę na urządzeniu użytkownika, z testem urządzenia i zapasem na serwerze | prywatność i zero CPU serwera dla wydolnych telefonów | [ADR 0001](docs/adr/0001-on-device-speech-recognition.md) (Accepted) |
| Jeden silnik głosu, Supertonic, zamiast poziomu darmowego i płatnego | na ucho wystarczająco dobry i dużo tańszy w utrzymaniu; zastępuje [ADR 0002](docs/adr/0002-two-tier-tutor-voice.md) | [ADR 0003](docs/adr/0003-single-voice-supertonic.md) (Accepted) |
| Druga maszyna dodaje moc syntezy; wybór dla każdego zdania, limit czasu i bezpiecznik | mniejsze opóźnienie bez wynajmowania większego serwera; konto tunelu nie ma powłoki i niczego nie przekieruje na zewnątrz | [ADR 0004](docs/adr/0004-second-machine-for-voice-capacity.md) (**Proposed**, działa na próbę) |
| Wołać Claude API bezpośrednio, przez jeden mały moduł | mniej podmiotów widzi rozmowę; kosztem łatwej zmiany dostawcy | [ADR 0005](docs/adr/0005-claude-api-directly.md) (Accepted) |
| Rozmowy w Postgresie, dopiero po zgodzie; odpowiedź nigdy nie czeka na zapis | rozmowa działa dalej, gdy baza jest niedostępna | [ADR 0006](docs/adr/0006-conversations-and-notes-in-postgres.md) (**Proposed**) |
| Publiczny dostęp przez Cloudflare Tunnel | żadnego otwartego portu; ceną jest to, że Cloudflare może czytać ruch | [ADR 0007](docs/adr/0007-public-access-through-cloudflare-tunnel.md) (Accepted) |
| Jeden rekord zużycia na żądanie do API, bez treści | koszt i opóźnienie są mierzone, nie zgadywane | [ADR 0008](docs/adr/0008-api-usage-records.md) (**Proposed**) |

Warto też zajrzeć do: podziału na tury pomyślanego dla uczących się (pauza nigdy nie kończy tury;
[jak to działa](docs/using-the-app.pl.md#jak-zakończyć-swoją-wypowiedź-fraza-końcowa)), [modelu bezpieczeństwa](docs/security.md)
opisanego dla każdej instalacji, zależności z przypiętymi hashami i modeli sprawdzanych sumami kontrolnymi.

## Pomiary

Wszystkie próbki są małe. To pomiary instalacji jednej osoby, nie benchmarki.

**Synteza mowy jednego zdania**, mediana z 5 przebiegów, VPS z 2 vCPU i 4-rdzeniowy serwer z laptopa osiągany przez tunel
([ADR 0004](docs/adr/0004-second-machine-for-voice-capacity.md), 2026-12-31):

| Zdanie | Sam VPS | Worker domowy, przez tunel |
|---|---|---|
| 42 znaki | 2,33 s | 1,22 s |
| 81 znaków | 3,54 s | 1,88 s |
| 158 znaków | 5,71 s | 3,28 s |

**Czas do pierwszego dźwięku bez modelu.** Całe tury przez kod serwera z atrapą modelu, jeden użytkownik, więc czas samego
modelu dochodzi dodatkowo, a sieć telefonu nie jest wliczona: mediana **1,24 s** z workerem (57 tur) wobec **2,27 s** na
samym VPS (5 tur). Gdy maszyna domowa zawiesza się bez zamknięcia połączenia, 2 z 10 tur trwały 8,4 s.

**Pojemność: cel dziesięciu użytkowników naraz nie jest spełniony.** Test obciążeniowy samych silników mowy, każdy
użytkownik prosi co 60 s o odpowiedź długości ok. 250 znaków, kroki po 8 minut, jeden układ przyjść (liczby użytkowników
należy traktować jako plus minus jeden):

| Układ | Użytkownicy, przy których 95% odpowiedzi zaczyna się w ciągu 3 s | Odpowiedzi na minutę przy nasyceniu |
|---|---|---|
| Sam VPS | 1 | 5,3 |
| Sam serwer z laptopa | 5 | 9,4 |
| Oba | 6 | 13,2 |

Aplikacja webowa obsługuje też nadal jedną turę naraz.

**API modelu**, z raportu zużycia publicznego serwera: 17 żądań w jednym dniu (2026-12-31), jedno konto. Koszt jest
liczony z cennika, nie z faktury.

| Model | Odpowiedzi | Koszt na odpowiedź | Czas do pierwszego tekstu, p50 / p95 | Trafienia w cache promptu |
|---|---|---|---|---|
| Haiku 5.5 | 10 | 0,00024 USD | 0,61 s / 1,52 s | 65% |
| Sonnet 5.6 | 7 | 0,00291 USD | 1,17 s / 1,30 s | 85% |

**Rozpoznawanie na urządzeniu** ([ADR 0001](docs/adr/0001-on-device-speech-recognition.md)): sześć zdań, jedna osoba
mówiąca, dwa telefony z Androidem z różnymi nagraniami. Moonshine base potrzebował 1,8 s i zrobił 5 błędów na 99 słów na
telefonie średniej klasy oraz 3,1 s i 11 błędów (7 z jednego pustego wyniku) na starym. Whisper `small.en` na komputerze
zrobił po 2 błędy na każdym zestawie.

Niezmierzone: czas od końca wypowiedzi do pierwszego dźwięku na prawdziwym telefonie przez wdrożenie publiczne oraz jakość
samej nauki. Instalacja na jednym komputerze ma osobny [benchmark Sonnet i Haiku](docs/benchmark.md).

## Obserwowalność

| Co | Stan |
|---|---|
| Jeden rekord zużycia na każde żądanie do API modelu: tokeny, koszt, czas do pierwszego tekstu, wynik; nazwy w stylu OpenTelemetry GenAI; Postgres, a bez bazy prywatny plik; polecenie raportu. Bez treści wiadomości | **Zrobione** |
| Spany i metryki OpenTelemetry dla tur, rozpoznawania mowy, wywołania modelu i syntezy, zapisywane jako linie JSON albo na konsolę. **Domyślnie wyłączone** | **Zrobione** |
| Eksport OTLP do samodzielnie hostowanego Langfuse (trace'y) | **Planowane, niezrobione** |
| Zestaw ewaluacyjny dla odpowiedzi lektora | **Planowany, niezrobiony** |

## Szybki start (jeden komputer)

Linux albo Windows z WSL2. Python 3.10+ z [uv](https://docs.astral.sh/uv/) (lub `python3-venv`), ok. 1,6 GB dysku (podczas
instalacji miej 3 GB wolnego), zalecane 4+ rdzenie i 8 GB RAM, bez GPU. Potrzebny jest klucz
[Claude API](https://platform.claude.com); odpowiedzi są rozliczane z tego klucza.

```bash
git clone https://github.com/Heleniakmichal/ai-tutor.git && cd ai-tutor
scripts/setup.sh --skip-agent        # środowisko wirtualne, pakiety z hashami, ok. 1 GB modeli, kontrola
```

Dopisz dwie linie do pliku `.env` utworzonego przez setup:

```
AI_TUTOR_AGENT=api
AI_TUTOR_ANTHROPIC_API_KEY=twój-klucz
```

```bash
.venv/bin/python -m ai_tutor         # nasłuchuje tylko na 127.0.0.1:8765
scripts/show-link.sh                 # w drugim terminalu: wypisuje prywatny link; otwórz go w przeglądarce
```

Link zawiera token dostępu: traktuj go jak hasło. Domyślnie wysyłanie jest ograniczone do 200 odpowiedzi i 0,50 USD
dziennie.

* **Z telefonu:** przeglądarki udostępniają mikrofon tylko przez HTTPS. [Instalacja lokalna](docs/local-setup.pl.md) robi to
  przez Tailscale, a także opisuje uruchamianie jako usługę i backend OpenCode (subskrypcja Claude zamiast klucza API).
* **Supertonic i druga maszyna:** [configuration](docs/configuration.md#supertonic-voice-worker-telemetry-and-load-test)
  (po angielsku).
* **Publiczny serwer:** [operations](docs/operations.md#the-public-server) (po angielsku; `scripts/deploy-vps.sh`,
  Cloudflare Tunnel, `scripts/deploy-worker.sh`). Skrypt zakłada, że na serwerze działa już Postgres. Cloudflare Access
  ustawia się w panelu Cloudflare; repozytorium nie ma do tego skryptu.

## Prywatność i bezpieczeństwo

Dla wdrożenia publicznego:

* **Dźwięk:** przy rozpoznawaniu na urządzeniu Twój głos zostaje w telefonie. Gdy telefon jest za słaby, jeszcze niegotowy
  albo nie radzi sobie z fragmentem, ten dźwięk trafia na serwer, na czas rozpoznawania leży w pliku tymczasowym i nie jest
  przechowywany.
* **Anthropic** dostaje tekst Twoich wypowiedzi, ostatnią historię, instrukcje lektora i ewentualne notatki. Usuwa dane
  wejściowe i wyjściowe API w ciągu 30 dni, z wyjątkami (naruszenie zasad użytkowania: do 2 lat; wymogi prawne). Przycisk
  wiadomości uruchamia tam także wyszukiwanie w sieci.
* **Cloudflare** kończy TLS, więc **może czytać wszystko**: hasło, ciasteczka, tekst i dźwięk w obu kierunkach.
* **Własne maszyny:** worker domowy dostaje tekst odpowiedzi, po jednym zdaniu. Rozmowy są zapisywane dopiero po Twojej
  zgodzie, a aplikacja nie szyfruje wierszy; kopie zapasowe mają wygasać po 60 dniach. Dostawca serwera i administrator
  mogą technicznie odczytać to, co na nim leży.
* **Dostęp:** Cloudflare Access, potem własne logowanie aplikacji z ograniczaniem prób; serwer nasłuchuje tylko na loopback.
* Głos, który słyszysz, jest generowany maszynowo. Bez analityki, bez zasobów z CDN.

Przy instalacji na jednym komputerze nie ma Cloudflare; tekst trafia do dostawcy modelu. Pełny
[model bezpieczeństwa](docs/security.md) (po angielsku).

## Dokumentacja

| Po polsku | |
|---|---|
| [Instalacja lokalna](docs/local-setup.pl.md) | lista kontrolna: komputer, telefon, Tailscale |
| [Korzystanie z aplikacji](docs/using-the-app.pl.md) | tryby i przyciski, fraza końcowa |
| [Konfiguracja](docs/configuration.pl.md) | ustawienia, backend API, zapisane rozmowy, głosy |
| [Obsługa](docs/operations.pl.md) | start, stop, logi, szybkie naprawy |
| [Testy i znane ograniczenia](docs/development.pl.md) | jak testować i co nie jest sprawdzone |

Tylko po angielsku: [architecture](docs/architecture.md) · [security](docs/security.md) ·
[public server operations](docs/operations.md#the-public-server) · [troubleshooting](docs/troubleshooting.md) ·
[Tailscale](docs/tailscale-serve.md) · [benchmark](docs/benchmark.md) · [calls with the screen
off](docs/using-the-app.md#screen-off-or-another-app-during-a-call). Najpierw przy kłopotach uruchom
`.venv/bin/python -m ai_tutor --check`.

## Licencja

**MIT**, Copyright (c) 2026 Michał Heleniak ([LICENSE](LICENSE)), bez gwarancji. Oprogramowanie i modele, które ai-tutor
instaluje, zachowują własne licencje: część to GPL, domyślny głos zapasowy jest tylko do badań (można go
[zastąpić](THIRD_PARTY_NOTICES.md#fully-permissive-setup-no-research-only-voice)), a model Supertonic ma ograniczenia
użycia. Przed rozpowszechnianiem lub użyciem komercyjnym przeczytaj [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
