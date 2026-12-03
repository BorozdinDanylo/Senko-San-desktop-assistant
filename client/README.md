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
/opt/senko/.venv/bin/senko send interrupt
/opt/senko/.venv/bin/senko microphone
/opt/senko/.venv/bin/senko microphone on
/opt/senko/.venv/bin/senko microphone off
/opt/senko/.venv/bin/senko microphone switch
```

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

`senko send interrupt` emits the Desktop's local interruption event: playback
stops, queued audio is cleared, and later chunks belonging to interrupted
responses are discarded. New LLM responses can play normally. This also works
with Core absent. An enabled microphone emits the same event once per recording
after two seconds of buffered audio, using the existing volume/silence detection.
The recording continues and is submitted normally after silence. A disabled
microphone cannot trigger interruption. This does not cancel LLM/TTS generation.

Core and Desktop must be updated together because reply audio now carries a
response ID in the D-Bus signal.
