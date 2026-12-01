# Senko CLI and Desktop

Prepare the application and independent router as described in
[deployment](../deployment/README.md). Install this checkout's launcher from the
repository root:

```bash
mkdir -p "$HOME/.local/bin"
ln -sfn "$(pwd)/scripts/senko" "$HOME/.local/bin/senko"
```

Keep the checkout in place and include `~/.local/bin` in your PATH. Default
credentials are `~/.config/senko/cli.ticket` for CLI and
`~/.config/senko/desktop.ticket` for Desktop (or under `$XDG_CONFIG_HOME`). Both
files must be private to your user. You also need membership in `senko-ipc` and
a new login session after joining the group. Never run Desktop as root.

```bash
senko --help
senko status
senko microphone
senko microphone on
senko microphone off
senko microphone switch
/opt/senko/.venv/bin/python -m senko_client
```

`status` calls Core's registered status procedure, so router reachability alone
is insufficient. `microphone` reads Desktop's state; actions call Desktop
**directly**, even with Core stopped. An action succeeds after Desktop applies
the setting. Device availability is separately reported as `active` by the RPC
state; an enabled microphone retries an unavailable audio device. WAMP errors,
timeouts, missing tickets, or missing providers produce a nonzero CLI exit.

Desktop subscribes to global reply audio and retains its local audio queues and
events. Future Tray clients can subscribe to microphone state changes; Desktop
needs no Tray-specific integration. Protocol details are in
[the shared contracts](../protocol/README.md).
