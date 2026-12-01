# Senko IPC contracts

The shared realm is `senko`. All application traffic uses Autobahn asyncio,
MessagePack, and WAMP RawSocket over `/run/senko/senko.sock`. Crossbar owns the
socket, sessions, routing, registrations, request IDs, errors and cancellation.
No application component listens on TCP or WebSocket.

| URI | Kind | Provider/publisher | Caller/subscriber |
| --- | --- | --- | --- |
| `senko.core.audio.submit` | RPC | Core | Desktop |
| `senko.core.status` | RPC | Core | CLI |
| `senko.core.audio.output` | Event | Core | Desktop(s) |
| `senko.desktop.microphone.get` | RPC | Desktop | CLI, future Tray |
| `senko.desktop.microphone.set` | RPC | Desktop | CLI, Core |
| `senko.desktop.microphone.changed` | Event | Desktop | future Tray(s) |

`audio.submit(data: bytes)` accepts at most 10 MiB of little-endian float32,
mono, 16 kHz microphone samples. It returns `{"message": "Audio has been
processed"}` when Core's local audio event has been handled/enqueued, as before;
this does not mean speech recognition or a reply has finished. Misaligned,
oversized or nonbinary input raises `senko.error.invalid_audio`. Encoded reply
audio (WAV/etc.) remains opaque bytes on `audio.output`, broadcast to subscribers.

`microphone.set(action: str)` accepts `on`, `off`, `switch` and returns the state.
`get()` returns the same `{"enabled": bool, "active": bool}` dictionary.
`enabled` is the recording setting; `active` means the audio device opened
successfully. An enabled microphone can be inactive while retrying PipeWire.
Invalid actions raise `senko.error.invalid_argument`. Changes to the setting and
to hardware activity publish the state after the change. Idempotent settings do
not create another setting change. Local component events remain independent.
Subscribe first, then call `get()` to initialize a Tray; repeat after reconnect.
Events are live, not retained or replayed. No Tray implementation is included.

Each process reads its own private ticket, by default
`$XDG_CONFIG_HOME/senko/{core,desktop,cli,tray}.ticket` (XDG defaults to
`~/.config`). `SENKO_WAMP_TICKET_FILE` overrides that path. Core's systemd unit
sets it to `/etc/senko-core/wamp.ticket`. CLI needs its own WAMP ticket, never Core API
credentials. See [deployment](../deployment/README.md) for role permissions.

`WampClient` integrates Autobahn's `Component` with the existing asyncio loop.
The join callback registers procedures/subscriptions anew on every session;
readiness is exposed only after setup completes. Native retries use backoff from
0.5 to 5 seconds with jitter. Missing/wrong credentials fail without readiness;
authorization and RPC errors retain their WAMP URIs. Offline calls fail rather
than replaying side effects. Calls default to 10 seconds, with a native WAMP
millisecond timeout and an asyncio deadline. Cancelling the returned task sends
native WAMP cancellation. Disconnect fails pending calls; native callee tasks
are cancelled during session cleanup. Both application entry points supervise
the component's lifetime and close it during signal-driven shutdown.

Compatibility fixes for the pinned libraries are explained in
[the deployment guide](../deployment/README.md). These are required: reinstalling
a dependency requires reapplying its version-checked patch.

RawSocket permits a maximum **encoded WAMP message** of 16 MiB. Binary bytes,
nested dictionaries/lists, strings, numbers, booleans and null use MessagePack;
NumPy arrays are explicitly converted to float32 bytes. Arbitrary Python objects
are not a wire format. The existing 10 MiB input allowance fits unchanged.
The old Desktop accepted reply bodies up to 16 MiB; WAMP adds envelope overhead,
so a body exactly at that old ceiling cannot fit a single RawSocket message.
Oversized messages are rejected by Autobahn; no custom chunking protocol or
packet framing is introduced. This boundary is a compatibility limitation.

Only one Desktop registers the microphone procedures in a realm. A duplicate
provider gets WAMP's registration error and retries setup; it cannot silently
replace the existing provider. Multiple independent CLI and event subscriber
sessions are supported. A future local Bridge can register the same `senko.core.*`
procedures and publish the same output topic instead of local Core, without
changing clients. No Bridge, remote transport or VPS networking is implemented.
