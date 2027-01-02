# Using the app

What the page does during a call. Setting it up: [local setup](local-setup.md); settings: [configuration](configuration.md).
Rows about OpenCode, the model variants and the context project apply to the default (OpenCode) backend; what differs with
the Claude API is listed in [configuration](configuration.md#the-claude-api-backend-ai_tutor_agentapi).

## Controls

On a phone, the call buttons stay at the bottom and the settings are under **Options** (closed until you tap it). On a wide
screen (about 900 px and up, or a phone held sideways) the conversation is on the left and the controls are in a sidebar.

| Control | What it does |
|---|---|
| **Mode** | **Chat** (no corrections) · **Tutor** (default: recasts your mistake + at most one short tip) · **Strict** ("Better: ..." for every error) · **Interview** (job-interview practice; uses your CV/prep files if a context project is set, otherwise starts by asking for a short pitch) |
| **Model** | **Sonnet** (default) or **Haiku**. One OpenCode session serves both, so switching mid-conversation keeps the history. Sonnet stays the default: in the benchmark its first text came ~1.5 s earlier and the first audio ~0.9 s earlier (see [benchmark](benchmark.md)) |
| **Effort** | reasoning effort of the model: **Default** (no variant) · **Low** · **Medium** · **High**; remembered per browser, shown in the answer label (*Al · Sonnet · low*) and in the state line. Lower effort usually shortens the time to the first text; try it and see what suits you (no measured numbers yet). Technically it is an OpenCode model *variant*: `--model claude-agent/sonnet#low` ([docs](https://opencode.ai/docs/models/), *Variants*). `xhigh` / `max` are intentionally not offered |
| **End phrase** | the phrase that sends your turn ([below](#how-to-end-your-turn-the-end-phrase)); empty = the server's `AI_TUTOR_END_PHRASE` |
| **Restart server** | restarts the server on the computer (confirm dialog; about 20 s; systemd service only). See [Operations](operations.md) |
| **Microphone** | which input records, in the call and on `/stt-test`; **Default (as before)** unless you choose ([below](#which-microphone-records)) |
| **Echo cancellation** | on by default. Off: nothing removes the tutor's voice from what the microphone picks up, so on a loudspeaker the tutor may hear itself |
| **Send** / **Clear** | appear while something is waiting to be sent: send it now / throw it away |
| **Voice** | the installed Kokoro/Piper/Supertonic voices (default `kokoro:af_heart`); remembered per browser. Where the page speaks the replies itself, voices marked **server only** are spoken by the computer |
| **Voice steps on this device** | only for [speech on this device](#who-speaks-the-reply): 3 (faster, rougher), **5** (default) or 8; applies from the next reply |
| **Speed** | server-side: `AI_TUTOR_SPEED` (default 0.95; 1.0 = model default) |
| **Let me interrupt the tutor** | speak over the tutor to stop it (use headphones; off by default; experimental) |
| **New conversation** | asks first, then removes the messages from the page and starts a fresh OpenCode session ([reload](#reload-and-starting-over)). With [saved conversations](configuration.md#saved-conversations-and-notes-api-backend-with-postgres) it asks nothing: the previous one is kept |
| **Chats** (top of the page) | only with a database: the saved conversations (open, continue, delete, delete all, new) |
| **Sign out** | asks first, then signs this browser out, removes the stored messages and ends the conversation for the tutor |
| **What's new in my project?** | only visible with a context project: the tutor looks at the folder and summarises recent changes |

## Which microphone records

A Bluetooth headset's own microphone is recognised much worse than the phone's (measured on one Android phone with the
same 20 sentences: server 51 % of words right against 95 %). **Options → Microphone** chooses another input. The choice
and the **Echo cancellation** switch are remembered per browser, apply from the next part of what you say (a running call
opens the microphone again) and from the next call, and a chosen input that has gone is replaced by the default one, with
a line in the chat. Names are listed once the browser has been allowed to use the microphone (**Find microphones**).

Chrome and Brave on Android list no microphones, only routes that set sound and microphone together: *Speakerphone*,
*Headset earpiece*, *Bluetooth headset*, *Wired headset*, *USB audio*. To listen in Bluetooth headphones and record with
the phone, try **Speakerphone** with **Echo cancellation off**. This follows from the sources of Chromium and Android,
not from a test on a phone: with echo cancellation on, the phone goes into call mode and all sound follows the chosen
route; with it off it does not. How to check it: [operations](operations.md#which-microphone-records-on-a-phone).

## Before you can talk

Your device recognises your speech and speaks the replies itself. **A call can be started only when both models are
downloaded and loaded**; meanwhile a box above the Call button says what is happening, and the conversation and saved
chats can be read.

| The box says | What to do |
|---|---|
| *Setting up speech on this device*, with the stage and megabytes | wait; keep the page open |
| *Waiting until this page is in front* | come back to the page |
| *One download before you can talk* | tap **Continue** (about 414 MB), or choose a voice marked *server only* in Options |
| *the download failed*, *the server could not be reached*, *the list of voices did not arrive*, *its program did not load* | check the connection, tap **Try again** |
| *the chosen voice did not download* | **Try again**, or choose another voice |
| *the app did not load completely*, *The setup stopped moving* | tap **Reload** |
| *sign in again* | tap **Sign in again** |
| *the app is open in another tab* (or *another tab is setting this up*) | close the other tab, tap **Try again** |

Where the device cannot (too weak, not enough memory or room, too slow, a browser that cannot run it), the call opens at
once and the computer does that part; the line under the call buttons says so and why.

## Who speaks the reply

Where the computer offers it ([configuration](configuration.md#speech-synthesis-on-the-phone)), your device speaks the
tutor's replies itself. The computer's voice speaks only where the device cannot, and to finish a reply that fails. The
line under the call buttons says which of the two it is, and why.

* **First time:** about 414 MB, once. The sign-in page says so and shows the licence; the download then starts by itself.
  A browser that was signed in before shows the size, the licence and a **Continue** button on the call page, and
  downloads nothing until you tap it. It does not check for mobile data, so use Wi-Fi if that matters.
* **Later:** nothing to do. The model is loaded when the page opens, which takes a few seconds.
* **Try this device again** appears when the browser has remembered that the device cannot (not enough memory, too slow,
  or the page closed twice while the voice was running).

## Reload and starting over

A reload, or closing and reopening the installed app, keeps the conversation: the messages come back and the tutor still
remembers them. Nothing is sent or spoken again.

* The **messages** are stored only in that browser (`localStorage`, the newest 200, about 100,000 characters). They are not
  encrypted: whoever can use the unlocked phone can read them. Without storage (blocked, full) the app works as before and
  a reload starts with an empty page.
* The tutor's **memory** is the OpenCode session on the computer. It goes on across reloads and server restarts. When it
  cannot (the session was deleted from OpenCode, the context folder changed, **New conversation** on another device), the
  page says in the chat that the messages above are no longer remembered.
* **New conversation** and **Sign out** remove the messages. So does the sign-in page (the sign-in expired, the password
  was changed or the token rotated). Another tailnet user signing in on the same browser does not get them, nor the
  tutor's memory of them. Two people who share one password on one browser can only be told apart by **Sign out**.

## How to end your turn (the end phrase)

You may pause for a few seconds to find a word: **a pause does not end your turn.** You end it by saying a phrase,
by default **"that's over for now"**.

1. While you talk, the page cuts your speech into *segments* at short pauses (0.9 s) and transcribes each in the background
   (`POST /api/segment`). What was understood so far shows in a dashed bubble "You (not sent yet)".
2. When the text **ends with the phrase**, the phrase is removed and the whole text is sent as **one** turn
   (`POST /api/text-turn`). A phrase in the *middle* of a sentence ("I told him that's over for now because...") does **not** send anything.
3. **Never stuck:** after **10 s of silence** (safety timeout, counts down in the hint line) what you said is sent anyway; **Send**
   sends it now (it waits for the part still being recognised); **Clear** throws it away. Hanging up, Mute and "New conversation" also clear it.
4. The phrase alone (nothing before it) is ignored. Matching ignores case/punctuation and tolerates small recognition slips
   ("that is over for now", "that's over for no", up to two trailing words like "okay" / "thank you").

| Setting | Default | Where |
|---|---|---|
| `AI_TUTOR_END_PHRASE` (`AL_VOICE_END_PHRASE`) | `that's over for now` | `.env`; also the **End phrase** field in the page (per browser, empty = server value) |
| `AI_TUTOR_END_TIMEOUT_MS` (`AL_VOICE_END_TIMEOUT_MS`) | `10000` (allowed 1000-120000) | `.env` |

**Measure how well your phrase is recognised** (numbers only, never the text, are logged): `journalctl --user -u ai-tutor | grep 'turn model='`
(or the terminal where the server runs). Every turn ends with e.g. `end=phrase segments=3 phrase_edits=0 since_speech_end_ms=3045
speech_end_to_first_audio_ms=6537`. `end=phrase|timeout|button` says how the turn was ended; count `phrase` against the others after a few
days. A `timeout`/`button` turn with a small `phrase_edits` (about 8 or less) is probably a phrase that Whisper heard wrongly (the live bubble
shows what it heard). Tips: [troubleshooting](troubleshooting.md#my-end-phrase-is-not-recognised).

## Screen off or another app during a call

Android browsers silence a web page's microphone once the screen is off (an experimental browser flag can change that).
The page keeps the screen on by itself during a call, so instead of the power button use:

* **Lock screen** (a button shown during a call): the page turns pure black (an AMOLED panel then draws little), goes
  fullscreen where the browser allows it and ignores all touches, keys and the back button. The call goes on. To unlock,
  press and hold the small circle in the middle for 1.5 s (touch the screen to see it). The end of the call removes the
  cover by itself. It locks the page, not the phone: Home, the notification shade and the power button still work.

If you press the power button or switch apps anyway:

* The listening loop runs from the audio thread, not from page timers (which a hidden page gets about once a second), so
  pauses, the end phrase, the silence timeout and the spoken replies are meant to work as with the screen on.
* On Android the call also shows as a media notification. **Pause there hangs up**, and so does the play/pause button of a
  headset.
* **No guarantee.** Android, the battery saver (MIUI is strict) or the browser can still stop the page or silence the
  microphone. When the page is hidden and the microphone gives nothing but digital silence (or is muted by the system) for
  5 s while the page is listening, it says so aloud, once each time the page is hidden: "I can't hear you with the screen
  off. Please unlock your phone." (`web/mic-warning.mp3`, made with the project's own TTS).
* To see what your phone does, the server logs lines about a hidden call:
  `journalctl --user -u ai-tutor | grep 'call visibility'`. One when it is hidden (`ev=hidden`), one every 15 s (`ev=beat`,
  about those 15 s), one if the system mutes the microphone (`ev=mute`), one when the spoken warning is played (`ev=warn`), and one on the way back or at hang-up
  (`ev=visible` / `ev=end`, about the whole time). Numbers only, never words or audio:
  * `rms_max`, `rms_mean`: how loud the microphone was (the page notices speech above about 0.02); `zero_pct`: share of
    steps with pure digital silence; `near_pct`: share below 0.001, zeros included.
  * `muted` / `mutes`: the system's mute on the microphone now / times it was switched on; `mic`, `ctx`: the worst state of
    the microphone / audio engine.
  * `voiced_ms` out of `listen_ms`: speech found while the page was listening; `segs`: parts of speech sent; `rec_bytes`:
    size of what the recorder produced.
  * `ticks` (about 30 per second is healthy), `gap_ms` (longest stall), `audio_clock=1` (the loop ran from the audio thread).
