# Testy i znane ograniczenia

[README po polsku](../README.pl.md) · English: [development.md](development.md)

Moduły i przebieg żądania: [architecture](architecture.md). Decyzje: [ADR](adr/). Oba po angielsku.

## Testy

```bash
.venv/bin/python -m unittest discover -s tests            # 523 testy, ok. 70 s 2027-01-01 (13 pominiętych); testy z prawdziwymi silnikami pomijają się bez modeli / pakietów opcjonalnych
# warstwa bazy na JEDNORAZOWYM Postgresie (każdy test usuwa jego tabele; nazwa bazy musi kończyć się na _test):
docker run -d --name tutor-test-pg -e POSTGRES_PASSWORD=test -e POSTGRES_DB=tutor_test -p 127.0.0.1:55432:5432 postgres:17
TUTOR_TEST_DATABASE_URL=postgresql://postgres:test@127.0.0.1:55432/tutor_test .venv/bin/python -m unittest discover -s tests -p test_db_postgres.py
docker rm -f tutor-test-pg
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

## Znane ograniczenia (uczciwa lista)

* **Fraza końcowa zależy od tego, czy Whisper ją usłyszy.** Sprawdzona na mowie syntetycznej w Chromium bez interfejsu, nie z prawdziwym akcentem ani mikrofonem. Jeśli bywa gubiona: dłuższa fraza, **Send** albo limit 10 s ([jak kończyć turę](using-the-app.pl.md#jak-zakończyć-swoją-wypowiedź-fraza-końcowa)).
* **Funkcje telefonu nie są systematycznie testowane.** Aplikacja jest używana na telefonie z Androidem, ale nie ma zapisanego
  sprawdzenia: przycisku „Lock screen”, mówionego ostrzeżenia o mikrofonie, ograniczeń MIUI/HyperOS w tle i nazw menu
  baterii, Mi Browser, zestawów Bluetooth i echa w prawdziwym pokoju. Testy automatyczne używają Chromium bez interfejsu z
  fałszywym mikrofonem.
* **iOS / Safari nie był testowany.** Kod przyjmuje MP4/AAC i ma obejścia dla iOS (odblokowanie dźwięku, osobny schowek ciasteczek aplikacji z ekranu głównego -> wklej link
  w okienko logowania), ale nigdy nie uruchomiono go na iPhonie.
* **Przerywanie lektora głosem („Let me interrupt the tutor”) nie było testowane na prawdziwym sprzęcie**, a bez słuchawek lektor słyszy sam siebie; pierwsze ~0,3 s przerywającej wypowiedzi ginie.
* Tylko angielski: Whisper `small.en` rozumie wyłącznie angielski; polskie słowa są źle rozpoznawane; odpowiedzi z polskimi znakami są pokazywane, ale nie czytane.
* System turowy, nie pełny dupleks: słucha, myśli, mówi. Na jednym komputerze z backendem OpenCode pierwszy dźwięk pojawia się ok. 5 s po zakończeniu Twojej wypowiedzi (Sonnet, 4 rdzenie CPU, [benchmark](benchmark.md)).
* Długie odpowiedzi: czytane jest tylko pierwsze ~800 znaków (reszta jako tekst).
* Rozwijane na Pythonie 3.10, Linux x86_64 (WSL2 Ubuntu) i OpenCode 2.4.5 (publiczny serwer i worker głosowy działają na Pythonie 3.12); inne wersje nie były testowane; zapasowa ścieżka pip w `setup.sh` była sprawdzona tylko do `pip install -r requirements.txt` w środowisku zrobionym przez uv (na maszynie testowej brak `python3-venv`).
* Pomysł z Harmonogramem zadań Windows i przekazywanie portów WSL w trybie NAT są **niesprawdzone**; `tailscale serve` zweryfikowano na Windows z siecią „mirrored” w WSL (Tailscale 1.84.2).
* Jedna tura naraz, jeden użytkownik. Wiele rozmów tylko z bazą (backend `api`); dwa urządzenia nie odświeżają się nawzajem na żywo: urządzenie pokazuje wiadomości z drugiego dopiero po powrocie na stronę.
* Zapasowy głos Piper `en_US-lessac-medium` pochodzi z danych **tylko do badań** - zob. [THIRD_PARTY_NOTICES.md](../THIRD_PARTY_NOTICES.md).
