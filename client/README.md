# Desktop and CLI

Prepare the application and private bus using
[deployment instructions](../deployment/README.md). Desktop runs inside the
user's audio session, never as root. The user must be allowlisted in the bus
policy and a member of `senko-ipc`; log out/in after changing group membership.
No component ticket or Core API credentials are required by the CLI.

```bash
/opt/senko/.venv/bin/python -m senko_client
```

In another terminal as the same desktop user:

```bash
/opt/senko/.venv/bin/senko --help
/opt/senko/.venv/bin/senko status
/opt/senko/.venv/bin/senko send "Привіт, Сенко!"
/opt/senko/.venv/bin/senko interrupt
/opt/senko/.venv/bin/senko microphone
/opt/senko/.venv/bin/senko microphone on
/opt/senko/.venv/bin/senko microphone off
/opt/senko/.venv/bin/senko microphone switch
```

`send "text"` submits a nonempty text request directly to Core's LLM queue,
using the same processing and spoken response as transcribed speech. The command
confirms acceptance without waiting for the LLM response. Core must be running;
the microphone can be off.

`status` calls Core's registered service. Microphone commands call the current
UID's Desktop directly and continue working with Core absent. State queries and
change signals distinguish enabled recording from actual device activity.
An enabled microphone retries an unavailable audio device. Failures return a
nonzero CLI exit. See [the contracts](../protocol/README.md) for cancellation,
message limits and future signal subscribers.

For this checkout's launcher, run from the repository root:

```bash
mkdir -p "$HOME/.local/bin"
ln -sfn "$(pwd)/scripts/senko" "$HOME/.local/bin/senko"
```

Keep the checkout in place and include `~/.local/bin` in PATH. Development/test
instances can set `SENKO_SOCKET_PATH` to their private Unix socket. Every component
of the instance must use the same path; the CLI always controls its own UID's
Desktop. No remote or network address is accepted.

`senko interrupt` emits the Desktop's local interruption event: playback
stops, queued audio is cleared, and later chunks belonging to interrupted
responses are discarded. New LLM responses can play normally. This also works
with Core absent. An enabled microphone emits the same event once per recording
after two seconds of buffered audio, using the existing volume/silence detection.
The recording continues and is submitted normally after silence. A disabled
microphone cannot trigger interruption. This does not cancel LLM/TTS generation.

Core and Desktop must be updated together because reply audio now carries a
response ID in the D-Bus signal.

The desktop client also exports a `org.kde.StatusNotifierItem` on the user's
**session bus**, independently of Senko's private IPC bus. It starts automatically
with `python -m senko_client`; no extra process or Python dependency is needed.
Waybar must have `"tray"` in its `modules-left`, `modules-center`, or
`modules-right`. Run the desktop client in the graphical session with
`DBUS_SESSION_BUS_ADDRESS` available (including in its systemd user environment).

The original, theme-independent microphone icons indicate:

- Green: microphone enabled and audio device active.
- Red, crossed out: microphone disabled.
- Yellow: enabled, waiting for the audio device to become available.

Hover for a textual state. The tray observes the same local
`Events.on_microphone_changed` hook that publishes the existing private D-Bus
`MicrophoneChanged(enabled, active)` signal, so CLI and Core changes are reflected
immediately. It reads the current state at startup, including changes made before
the tray started. It is currently a status indicator; clicks have no action.
The client retries a missing session bus and re-registers after a Waybar/watcher
restart. An unavailable tray does not prevent microphone or private IPC use.

Protocol reference: [StatusNotifierItem specification](https://specifications.freedesktop.org/status-notifier-item/latest-single/).

### Tray voice feedback and volume

The hourglass marks submitted microphone audio waiting for the first speech
sentence. A blue waveform replaces it during speech recognition. Hover to see
the latest STT duration in seconds, measured between the worker’s start and
finish notifications. This excludes recording, the microphone queue and reply
generation. An amber speaker marks speech preparation; a green speaker marks
desktop playback. Playback completion or interruption restores the current
microphone/mode icon. The tooltip retains the latest input-to-first-sentence
and sentence-to-playback timings until the next microphone submission. The
second interval includes TTS queueing, Fish Audio conversion, transfer, and
local playback startup; it does not measure physical speaker latency. Core
logs `Fish Audio conversion response=… duration=…s` separately for each conversion.

Scroll vertically over the tray icon to change Senko's voice volume by 5% per
event, from 0% to 200% (100% is the original level). A number replaces the icon
until one second after the last scroll, then the current state returns. Volume
changes apply during playback and affect only Senko; gain above 100% is clipped
to the valid sample range. The setting lasts for the desktop process lifetime.
