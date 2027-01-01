# Obsługa: start, restart, stop

[README po polsku](../README.pl.md) · English: [operations.md](operations.md)

Dotyczy [instalacji lokalnej](local-setup.pl.md).

Usługa zainstalowana przez `scripts/install-service.sh` to **użytkownikowa** jednostka systemd **`ai-tutor.service`** (`--name` zmienia nazwę),
nasłuchująca na `127.0.0.1:8765` (`AI_TUTOR_PORT`). Poniżej zamień `ai-tutor` / `8765`, jeśli wybrano inne wartości. Szczegóły: [docs/operations.md](operations.md) (po angielsku).

## Z komputera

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
* **Windows + WSL2:** po restarcie Windows WSL **nie** działa, więc nie działa też usługa: otwórz terminal Ubuntu (albo `wsl -d <dystrybucja>`) i nie zamykaj; patrz [praca ciągła](local-setup.pl.md#praca-ciągła).

## Z telefonu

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

## Szybkie naprawy

| Objaw | Przyczyna -> co zrobić |
|---|---|
| Okienko logowania / strona **401** | token zmieniony albo ciasteczko wygasło -> `scripts/show-link.sh --base-url https://...`, otwórz cały link raz |
| Wisi na **Thinking...** | uruchomienie agenta się zawiesiło -> **Restart server** (albo `systemctl --user restart ai-tutor`); tura sama się przerywa po 150 s |
| **Brak dźwięku** | głośność / tryb cichy telefonu; rozpocznij rozmowę dotknięciem; `python -m ai_tutor --check` pokaże zainstalowane głosy; odpowiedzi nieangielskie albo dłuższe niż ok. 800 znaków są tylko tekstem |
| **502 / Bad Gateway** z `tailscale serve` | serwer nie działa -> `systemctl --user start ai-tutor`, poczekaj ok. 20 s |
| `Address already in use` / usługa restartuje się co 5 s | **druga kopia działa na tym samym porcie** (zwykle uruchomiona ręcznie obok usługi) -> `ss -ltnp \| grep 8765`, zatrzymaj nadmiarową kopię, potem `systemctl --user restart ai-tutor` |
| Po restarcie Windows nic nie działa | WSL nie działa -> uruchom dystrybucję ([praca ciągła](local-setup.pl.md#praca-ciągła)) |

## Rozwiązywanie problemów (skrót)

Najpierw uruchom `.venv/bin/python -m ai_tutor --check`. Pełna tabela: [docs/troubleshooting.md](troubleshooting.md) (po angielsku).

* **Brak pytania o mikrofon** -> nie jesteś na linku `https://...ts.net` (zwykłe `http://` nie ma dostępu do mikrofonu) albo uprawnienie mikrofonu dla strony/Chrome jest zablokowane.
* **401 / okienko logowania** -> token został zmieniony albo ciasteczko wygasło: `scripts/show-link.sh --base-url https://...` i otwórz cały link ponownie.
* **Brak odpowiedzi** -> OpenCode niezalogowany / brak dostawcy `claude-agent` / agent niezainstalowany: spróbuj `opencode run --model claude-agent/sonnet "hi"`, potem `python -m ai_tutor --check`.
* **Wolna pierwsza tura** -> modele ładują się przy pierwszym użyciu (serwer ładuje je zawczasu przy starcie); kolejne tury to ok. 5 s do pierwszego dźwięku (backend OpenCode na jednym komputerze, [benchmark](benchmark.md)).
* **Moja fraza końcowa nie jest rozpoznawana** -> spójrz na przerywaną bańkę: pokazuje, co usłyszał Whisper. `small.en` może przekręcić krótką frazę przy Twoim akcencie; wybierz dłuższą, wyraźniejszą frazę (`AI_TUTOR_END_PHRASE=I have finished my turn now`), dotknij **Send** albo poczekaj na 10 s limit czasu. Szczegóły: [troubleshooting](troubleshooting.md#my-end-phrase-is-not-recognised).
* **Słowa nierozpoznane** -> model mowy jest wyłącznie angielski (`small.en`); **polskie słowa są rozpoznawane słabo** (wychodzą jako angielsko brzmiące domysły).
* **Rozmowa urywa się po zablokowaniu ekranu** -> użyj przycisku **Lock screen** zamiast przycisku zasilania; dla Chrome/Tailscale ustaw też baterię „Bez ograniczeń”. W logu serwera widać, co się działo: `journalctl --user -u ai-tutor | grep 'call visibility'`.
* **Wisi na „Thinking...” / 502 / nic nie odpowiada** -> patrz [Obsługa](operations.pl.md) (przycisk Restart, `systemctl --user restart ai-tutor`).
