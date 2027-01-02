# Korzystanie z aplikacji

[README po polsku](../README.pl.md) · English: [using-the-app.md](using-the-app.md)

Co robi strona podczas rozmowy. Wiersze o OpenCode, wariantach modelu i projekcie kontekstowym dotyczą domyślnego backendu (OpenCode); różnice przy Claude API opisuje [konfiguracja](configuration.pl.md#backend-claude-api-ai_tutor_agentapi).

## Opcje na stronie

| Element | Co robi |
|---|---|
| **Mode** | **Chat** (bez poprawek) · **Tutor** (domyślnie: powtarza Twoje zdanie poprawnie + najwyżej jedna krótka wskazówka) · **Strict** („Better: ...” przy każdym błędzie) · **Interview** (ćwiczenie rozmowy o pracę; korzysta z Twoich plików CV/przygotowania, jeśli ustawiono projekt kontekstowy, inaczej zaczyna od prośby o krótkie przedstawienie się) |
| **Model** | **Sonnet** (domyślny) albo **Haiku**. Jedna sesja OpenCode obsługuje oba, więc zmiana w trakcie rozmowy zachowuje historię. Sonnet zostaje domyślny: w benchmarku pierwszy tekst pojawiał się ok. 1,5 s wcześniej, a pierwszy dźwięk ok. 0,9 s wcześniej ([benchmark](benchmark.md)) |
| **Effort** | wysiłek rozumowania modelu: **Default** (bez wariantu) · **Low** · **Medium** · **High**; zapamiętywany w przeglądarce, widoczny w podpisie odpowiedzi (*Al · Sonnet · low*) i w linii stanu. Niższy wysiłek zwykle skraca czas do pierwszego tekstu; wypróbuj i zobacz, co Ci odpowiada (nie ma jeszcze zmierzonych liczb). Technicznie to *wariant* modelu w OpenCode: `--model claude-agent/sonnet#low` ([dokumentacja](https://opencode.ai/docs/models/), *Variants*). `xhigh` / `max` celowo nie są oferowane |
| **End phrase** | fraza wysyłająca Twoją turę ([niżej](#jak-zakończyć-swoją-wypowiedź-fraza-końcowa)); puste = `AI_TUTOR_END_PHRASE` serwera |
| **Restart server** | restartuje serwer na komputerze (okno potwierdzenia; ok. 20 s; tylko usługa systemd). Patrz [Obsługa](operations.pl.md) |
| **Microphone** | które wejście nagrywa, w rozmowie i na `/stt-test`; **Default (as before)**, dopóki nie wybierzesz ([niżej](#który-mikrofon-nagrywa)) |
| **Echo cancellation** | domyślnie włączone. Wyłączone: nic nie usuwa głosu lektora z tego, co zbiera mikrofon, więc na głośniku lektor może słyszeć sam siebie |
| **Send** / **Clear** | widoczne, gdy coś czeka na wysłanie: wyślij od razu / wyrzuć |
| **Voice** | zainstalowane głosy Kokoro/Piper/Supertonic (domyślnie `kokoro:af_heart`); zapamiętywane w przeglądarce. Gdy strona sama wypowiada odpowiedzi, głosy oznaczone **server only** czyta komputer |
| **Voice steps on this device** | tylko dla [mowy na tym urządzeniu](#kto-wypowiada-odpowiedź): 3 (szybciej, gorzej), **5** (domyślnie) albo 8; działa od następnej odpowiedzi |
| **Szybkość** | po stronie serwera: `AI_TUTOR_SPEED` (domyślnie 0,95; 1,0 = ustawienie modelu) |
| **Let me interrupt the tutor** | przerwanie lektora głosem (używaj słuchawek; domyślnie wyłączone; eksperymentalne) |
| **New conversation** | najpierw pyta, potem usuwa wiadomości ze strony i zaczyna nową sesję OpenCode ([odświeżenie](#odświeżenie-strony-i-nowa-rozmowa)). Z [zapisanymi rozmowami](configuration.pl.md#zapisane-rozmowy-i-notatki-backend-api-z-postgresem) o nic nie pyta: poprzednia zostaje |
| **Chats** (góra strony) | tylko z bazą: zapisane rozmowy (otwórz, kontynuuj, usuń, usuń wszystkie, nowa) |
| **Sign out** | najpierw pyta, potem wylogowuje tę przeglądarkę, usuwa zapisane wiadomości i kończy rozmowę po stronie lektora |
| **What's new in my project?** | widoczny tylko z projektem kontekstowym: lektor zagląda do folderu i streszcza ostatnie zmiany |

## Który mikrofon nagrywa

Mikrofon w słuchawkach Bluetooth jest rozpoznawany dużo gorzej niż mikrofon telefonu (pomiar na jednym telefonie z
Androidem, te same 20 zdań: serwer 51 % poprawnych słów wobec 95 %). **Options → Microphone** wybiera inne wejście.
Wybór i przełącznik **Echo cancellation** są zapamiętywane w przeglądarce, działają od następnego fragmentu wypowiedzi
(trwająca rozmowa otwiera mikrofon ponownie) i od następnej rozmowy, a gdy wybrane wejście znika, zastępuje je domyślne,
z informacją w czacie. Nazwy są widoczne dopiero po zgodzie na mikrofon (**Find microphones**).

Chrome i Brave na Androidzie nie pokazują mikrofonów, tylko trasy ustawiające dźwięk i mikrofon razem: *Speakerphone*,
*Headset earpiece*, *Bluetooth headset*, *Wired headset*, *USB audio*. Żeby słuchać w słuchawkach Bluetooth i nagrywać
telefonem, spróbuj **Speakerphone** z **wyłączonym Echo cancellation**. Wynika to ze źródeł Chromium i Androida, nie z
testu na telefonie: przy włączonym usuwaniu echa telefon przechodzi w tryb rozmowy i cały dźwięk idzie wybraną trasą;
przy wyłączonym nie. Jak to sprawdzić: [operations](operations.md#which-microphone-records-on-a-phone).

## Zanim zaczniesz mówić

Urządzenie samo rozpoznaje Twoją mowę i samo wypowiada odpowiedzi. **Rozmowę można zacząć dopiero, gdy oba modele są
pobrane i załadowane**; do tego czasu ramka nad przyciskiem Call mówi, co się dzieje, a rozmowę i zapisane czaty można
czytać. Napisy na stronie są po angielsku.

| Ramka mówi | Co zrobić |
|---|---|
| *Setting up speech on this device*, z etapem i megabajtami | czekać; nie zamykać strony |
| *Waiting until this page is in front* | wrócić do strony |
| *One download before you can talk* | dotknąć **Continue** (ok. 414 MB) albo w Options wybrać głos oznaczony *server only* |
| *the download failed*, *the server could not be reached*, *the list of voices did not arrive*, *its program did not load* | sprawdzić połączenie, dotknąć **Try again** |
| *the chosen voice did not download* | **Try again** albo inny głos |
| *the app did not load completely*, *The setup stopped moving* | dotknąć **Reload** |
| *sign in again* | dotknąć **Sign in again** |
| *the app is open in another tab* (albo *another tab is setting this up*) | zamknąć drugą kartę, dotknąć **Try again** |

Gdy urządzenie nie daje rady (za słabe, za mało pamięci lub miejsca, za wolne, przeglądarka tego nie obsługuje), rozmowa
otwiera się od razu, a tę część robi komputer; linia pod przyciskami to mówi i podaje powód.

## Kto wypowiada odpowiedź

Jeśli komputer to udostępnia ([konfiguracja](configuration.md#speech-synthesis-on-the-phone)), odpowiedzi lektora
wypowiada samo urządzenie. Głos z komputera mówi tylko wtedy, gdy urządzenie nie daje rady, oraz dokańcza odpowiedź,
która się nie udała. Linia pod przyciskami rozmowy pokazuje, który z nich mówi i dlaczego.

* **Za pierwszym razem:** ok. 414 MB, jednorazowo. Strona logowania o tym mówi i pokazuje licencję; pobieranie rusza
  potem samo. Przeglądarka zalogowana już wcześniej pokazuje na stronie rozmowy rozmiar, licencję i przycisk
  **Continue** i niczego nie pobiera, dopóki go nie dotkniesz. Strona nie sprawdza, czy to transfer komórkowy, więc
  jeśli to ważne, użyj Wi-Fi.
* **Później:** nic nie trzeba robić. Model ładuje się przy otwarciu strony, co trwa kilka sekund.
* **Try this device again** pojawia się, gdy przeglądarka zapamiętała, że urządzenie nie daje rady (za mało pamięci, za
  wolno albo strona dwa razy zamknęła się, gdy głos pracował).

## Odświeżenie strony i nowa rozmowa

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

## Jak zakończyć swoją wypowiedź (fraza końcowa)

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
[troubleshooting](troubleshooting.md#my-end-phrase-is-not-recognised).
