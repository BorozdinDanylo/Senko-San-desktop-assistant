# Senko private D-Bus contracts

All components connect to the independent private daemon at
`unix:path=/run/senko/senko.sock`. Set `SENKO_SOCKET_PATH` to an absolute filesystem
path for an isolated development/test instance. No system/session bus, TCP
endpoint, WebSocket, shared ticket or API credential is used for local IPC.

| Service | Path | Interface | Members |
| --- | --- | --- | --- |
| `org.senko.Core` | `/org/senko/Core` | `org.senko.Core1` | `Status`, `GetMode`, `SetMode`, `SubmitAudio`, `SubmitText`, `Cancel`; `ModeChanged`, `ResponseStarted`, `AudioOutput` signals |
| `org.senko.Desktop.u<uid>` | `/org/senko/Desktop` | `org.senko.Desktop1` | `CaptureScreen`, `GetMicrophone`, `SetMicrophone`, `TogglePushToTalk`, `FinishPushToTalk`, `WaitPlayback`, `Interrupt`, `Cancel`, `MicrophoneChanged` signal |

The transport resolves the authenticated D-Bus sender of each submission to
its account's Desktop name, including for short-lived CLI requests. The route
travels through transcription, dialogue and speech queues with the request.
An absent target never redirects to a different account. Unaddressed background
output requires exactly one connected Desktop. Global mode changes drain all
connected players. Service names are
owned natively with DO_NOT_QUEUE, without replacement flags. A duplicate provider
fails explicitly instead of stealing the existing service. A future local Bridge
can own `org.senko.Core` and export the same typed methods/signals in place of
local Core. No Bridge or remote networking is implemented. Desktop also exposes a session-bus StatusNotifierItem with a D-BusMenu for microphone and mode controls.

## Methods and signals

`Status() -> s` returns `ready` while Core's IPC service is registered. It does
not validate GPU, speech models, external API credentials or audio hardware.

`GetMode() -> s` returns `active`, `silent`, or `sleep` (the startup default).
`SetMode(mode: s) -> s` requests a mode transition and returns its target;
invalid values raise `org.senko.Error.InvalidArgument`. Workers and devices follow
asynchronously. `ModeChanged(mode: s)` publishes transitions from CLI, assistant
tools, and Codex wake-ups. Desktop subscribes to this and Core owner changes,
queries the current mode, and releases audio devices on disconnect. Core and
Desktop must be upgraded together. CLI exposes `senko mode [active|silent|sleep]`.
If a manual push-to-talk recording is active, a non-active mode request first
calls Desktop `FinishPushToTalk() -> b`, which closes the microphone and submits
nonempty buffered audio once. The request acknowledges its target while the actual
mode stays active. Core waits for STT, the complete LLM/tool cycle, TTS, outgoing
audio, and cancellable `WaitPlayback(operation: s, deadline_ms: u)` on Desktop
before applying the target. An empty recording needs no response wait. A later
non-active request replaces the pending target; active cancels it. Microphone off
also finishes/submits push-to-talk once but leaves Core active for the reply.

Text/audio submission requires active mode; otherwise it raises
`org.senko.Error.Sleeping`. Silent mode processes todo/background work without
speech. Sleep stops dialogue/audio workers while retaining IPC and running Codex
monitors; Codex results/errors wake Core into silent, preserving active mode if
already active. Enabling the microphone or starting push-to-talk requests active
mode first; microphone off does not change mode.

`SubmitText(operation: s, deadline_ms: u, text: s) -> s` enqueues text directly
for the existing LLM worker, preserving the original text. Empty or whitespace-only
input raises `org.senko.Error.InvalidArgument`; more than 16 MiB of UTF-8 raises
`org.senko.Error.TooLarge`. Success acknowledges enqueueing, without waiting for
generation or playback. CLI exposes this as `senko send "text"`.

`SubmitAudio(operation: s, deadline_ms: u, data: ay) -> s` accepts at most
10 MiB of little-endian float32 mono 16 kHz microphone samples. The result means
Core's existing local audio event was handled/enqueued, not that transcription
or a reply has finished. Misalignment/oversize raises `org.senko.Error.InvalidAudio`.
Encoded reply audio remains opaque bytes in `AudioOutput(response_id: s, data: ay)` and is
sent only to the selected Desktop, as are response and voice phase signals.

`ResponseStarted(response_id: s)` is emitted before each active-mode LLM generation. Its
UUID hex ID follows every text chunk through TTS into `AudioOutput` or `StreamPCM`; it stays
unique across Core restarts. Desktop tracks IDs from both signals.

VoiceStudio uses a cancellable Desktop method on the same Desktop.
`StreamPCM(operation: s, deadline_ms: u, response: s, stream: s, generation: u,
sequence: u, action: s, rate: u, channels: u, data: ay)` carries mono signed
16-bit little-endian PCM at 24000 Hz. Each fragment has a fresh stream UUID.
Start with `start` at sequence zero, send ordered `chunk` calls (up to 9600 bytes
each), then `end`. Control calls carry no audio. `cancel` aborts only the matching
stream even when the last acknowledged sequence is uncertain. Desktop applies
backpressure at five blocks. `WaitPlayback` includes the entire stream until
PortAudio drains it or it is interrupted. Upgrade both components together.

`Interrupt()` emits the Desktop's local `on_interrupt` event. The player stops
current audio, clears its queue, and rejects subsequent chunks for all response
IDs observed so far, including generations with no audio yet. Future response
IDs remain playable. CLI exposes this as `senko interrupt`. The enabled
microphone emits the same event once two seconds of a recording are buffered;
recording and submission continue. This is separate from operation cancellation
and calls Core's `InterruptSpeech()` to invalidate pending voice fragments and
cancel the current synthesis request. Text generation and storage continue. Interrupted IDs live for the Desktop
process lifetime. Signals are not replayed after reconnect. Core and Desktop
must be upgraded together for the changed `AudioOutput` signature (`say`).

`GetMicrophone() -> bb` returns `enabled, active`. `enabled` is the recording
setting; `active` means the audio device has successfully opened. An enabled
recorder may be inactive while retrying PipeWire. `SetMicrophone(operation: s,
deadline_ms: u, action: s) -> bb` accepts `on`, `off`, `switch`; it returns the
state after applying the setting, and invalid actions raise
`org.senko.Error.InvalidArgument`. Requests are serialized around microphone
changes. Idempotent settings do not emit another setting change.

`MicrophoneChanged(enabled: b, active: b)` is emitted after setting/activity
changes through the existing independent local microphone event. Subscribers
should subscribe first, query state, and repeat after daemon reconnect or a
Desktop name-owner change. Signals are live, not retained/replayed. The local
AsyncEvent systems and audio queues remain independent inside each component.

## Cancellation, deadlines and lifecycle

D-Bus does not cancel remote work when a local await is cancelled. Cancellable
methods therefore take an independent **256-bit random operation capability**,
encoded as 64 lowercase hex characters, plus a finite remote deadline. These
identify business work only. dbus-fast owns all transport serials and replies.
Do not log, publish or expose operation capabilities to unrelated callers.

`Cancel(operation: s) -> b` cancels matching business work and awaits its cleanup
before acknowledging `true`; it returns `false` if that operation has already
finished/is unknown. A cancelled operation returns `org.senko.Error.Cancelled`;
remote deadlines return `org.senko.Error.Timeout`. At most 256 operations per
service may run concurrently, and deadlines must be positive and at most five
minutes. The normal client deadline is ten seconds.

`BusClient.call(..., cancellable=True)` generates the capability, sends it with
the method call, and on local cancellation/timeout sends Cancel on the **original
connection**, waiting up to two seconds for acknowledgement. It never reconnects
to replay or cancel a side effect. A cancellation racing completed work cannot
undo committed changes. If transport loss prevents acknowledgement, remote
service disconnect cleanup cancels active work; a silently dead caller is
bounded by the service-side deadline. Killing a client cannot guarantee immediate
remote cancellation. Long-running Codex business-task cancellation IDs remain
unchanged and independent of these short IPC operations.

Readiness follows connection, method export, signal subscription and name
ownership. Native dbus-fast handles discovery, matches, routing and reply
correlation. A small lifecycle loop creates a new bus after EOF or a missing
socket, reinstalling services/subscriptions with backoff from 0.1 to five seconds.
Offline calls fail without queue/replay. Auth/policy/duplicate-provider setup
failures are terminal and surface through the existing application supervisor.
Signal-driven shutdown cancels outstanding outgoing calls while connected,
awaits business-operation cleanup, and disconnects. Stopping Core does not stop
the daemon or CLI-to-Desktop communication.

The `SenkoBus.send` public-API override discards only method returns/errors after
transport disconnect: dbus-fast 5.2.0 can otherwise try writing a late service
reply to a closed descriptor. It uses no private request tables and modifies no
installed library files. This is covered by the daemon-loss-with-active-work test.

## Payloads and security

The exact **16,777,216-byte application payload** is supported and tested in RPC
and actual reply-audio signals, without chunking. The private daemon allows
32 MiB full messages and 128 MiB per-connection input/output queues, leaving room
for headers. Audio input retains its existing 10 MiB business limit; reply audio
is explicitly limited to 16 MiB. Typed variants support nested dictionaries,
arrays, booleans and binary values. D-Bus has no generic null type; any future
nullable contract must define an explicit typed representation. Arbitrary
Python objects and NumPy arrays are not serialized implicitly.

Linux UIDs are the trust boundary. Desktop/CLI/future Tray/PTT within one UID
share permissions. Generated policy permits a desktop UID to own only its own
UID-suffixed Desktop name and invoke only that Desktop plus explicitly shared
Core. Other users cannot control/impersonate it or receive its state signals.
Core can address only allowlisted desktops. Adding a desktop account explicitly
authorizes sharing this assistant's Core/history/reply audio; this is not a
multitenant Core with private per-user histories. Use separate instances when
those Core resources must be isolated. Peer credentials, policy and sender-aware
signal routing are handled by the daemon; anonymous auth/monitoring are disabled.
See [deployment](../deployment/README.md) for provisioning and rollback.

`TogglePushToTalk(operation: s, deadline_ms: u) -> bbb` returns
`enabled, active, recording`. The first call remembers the microphone state,
starts it, and suppresses silence detection. The second submits the buffered
recording and restores the previous microphone state. `SetMicrophone` leaves the
state unchanged during manual recording. Desktop starts with its microphone off.

### Desktop vision

`CaptureScreen(operation: s, deadline_ms: u) -> ay` returns PNG bytes (up to
16 MiB). The desktop runs `grim -t png -` on Wayland or ImageMagick
`import -window root png:-` on X11. Install the matching command on the desktop;
Wayland requires a compositor supported by grim. Capture failures are returned
to the calling tool. Cancellation and deadlines terminate the capture process.

Senko can invoke `vision_screenshot` without arguments. The image is passed as
an image tool result to the next model response. Image payloads stay in memory;
conversation storage contains only a capture marker and the model's analysis.
