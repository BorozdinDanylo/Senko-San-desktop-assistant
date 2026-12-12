# Private D-Bus deployment

After cutover, follow the [manual acceptance commands](MANUAL_TESTS.md) for
cross-user authorization, microphone state, WAV upload/reply playback, existing
Core functionality and scheduled reconnection checks.

This checkout prepares `senko-bus.service` and updated Core integration; it does
not install units, change accounts or stop/start live services. Review the
[implementation report](IPC_REPORT.md) first. WAMP is preserved in commit
`9ecdd32` (`feat(ipc): migrate inter-component communication to WAMP`).

Use a distribution-supported `dbus-daemon` with the 1.16.4 security fixes or
later/backported equivalents, uv, Python 3.14+, and existing Core GPU/model/API
prerequisites. The daemon is a system package, not a Python dependency. The
application uses pinned `dbus-fast==5.2.0`, with no runtime Python dependencies.
No vendor patch or separate router Python environment is needed.

## Security and instance boundaries

The production daemon runs independently as `senko-bus`, group `senko-ipc`, and
uses only `/run/senko/senko.sock`. EXTERNAL authenticates kernel Unix credentials;
no anonymous authentication, TCP listener, WebSocket or component ticket exists.
The runtime directory is daemon-owned `0750`, preventing clients replacing the
socket; the socket is `0660`. Native daemon READY notification is followed by
ExecStartPost chmod, so systemd readiness includes the final socket mode.

Desktop, CLI, Tray and Push-to-Talk within one Linux UID are one trusted
principal. Each desktop name is `org.senko.Desktop.u<uid>`. Policy permits that UID
to own/control only its own name, access explicitly shared Core, and receive
only its own Desktop state plus shared Core output. Other desktop UIDs cannot
impersonate/control it or receive its state signals. Core owns only
`org.senko.Core` and can invoke allowlisted desktops. Monitoring/eavesdropping
privileges are not granted. The core/desktop UID split is mandatory in the
production generator; test/development instances can use one UID explicitly.

The generator resolves account names to numeric UIDs. Regenerate policy and the
Core environment when account UIDs or authorized users change. Its first
`--desktop-user` is Core's default microphone-control target. Additional desktop
users **explicitly share this Core**, including history, audio output and
assistant actions; this is not a multitenant assistant. Use separately configured
instances/socket paths when Core resources must remain private between users.
Do not add an account merely to let it use its own isolated assistant.

## Verify this checkout safely

These commands use only temporary daemons/sockets and do not touch live buses:

```bash
cd /tmp/Senko-San-routing
uv sync --locked --all-packages --extra memory
PYTHONPATH=client/src:core/src:protocol/src .venv/bin/python -m unittest discover -s tests -v
uv lock --check
uv pip check --python .venv/bin/python
```

The full Linux security test additionally needs rootless user namespaces,
`unshare`, `newuidmap`, and configured subordinate UID/GID ranges for the invoking
user. It creates no host users and changes no host groups. If these facilities
are unavailable, that test must be run on a suitable host before claiming actual
cross-UID verification. This task exercised it successfully with no skips.

Reproduce the optional daemon resource measurements:

```bash
uv sync --project evaluation/dbus --locked
uv run --project evaluation/dbus --locked python evaluation/dbus/measure.py
```

The measurement project contains only dbus-fast and the measurement tool psutil.
A normal install may copy large existing CUDA packages into a filesystem with a
small quota. For this temporary worktree, `uv sync --locked --all-packages
--link-mode symlink` avoided duplication by using the existing cache. Keep that
cache available for such a development environment; production should use its
normal supported installation policy and adequate disk space.

## Administrator preparation (manual, after review)

Run from an existing root shell only after installing the reviewed release under
`/opt/senko` through your normal release mechanism. Replace account names if the
host differs. Keep a rollback release, dependency locks and copies of installed
units/configuration. Do not change memory/model cache ownership or give Desktop
Core's API environment.

```bash
cd /opt/senko
getent group senko-ipc || groupadd --system senko-ipc
id senko-bus || useradd --system --gid senko-ipc --home-dir /nonexistent --no-create-home --shell /usr/bin/nologin senko-bus
usermod -aG senko-ipc Senka
usermod -aG senko-ipc caban
install -d -o root -g senko-ipc -m 0750 /etc/senko-bus
python3 deployment/configure_dbus.py /etc/senko-bus/prepared-v1 --core-user Senka --desktop-user caban
```

`prepared-v1` must be a **new** directory: generation refuses existing paths and
symlinks. Review both generated files. For a later update use a new staging
name, preserve the current files, compare changes and coordinate a restart.
There are no generated credentials or secrets.

```bash
cat /etc/senko-bus/prepared-v1/bus.conf
cat /etc/senko-bus/prepared-v1/core.env
install -o root -g senko-ipc -m 0640 /etc/senko-bus/prepared-v1/bus.conf /etc/senko-bus/bus.conf
install -o root -g senka -m 0640 /etc/senko-bus/prepared-v1/core.env /etc/senko-bus/core.env
```

The example authorizes only Senka and caban. Do not substitute wildcard users or
name ownership. `/etc/senka/core.env` from the existing deployment remains the
protected API environment read by systemd. The existing
`deployment/migrate_environment.py` is retained for older production upgrades;
review its requirements separately if that API file does not exist. This IPC
migration does not run it or rewrite API secrets.

## Cutover (manual scheduled downtime)

Stop the old Desktop with Ctrl+C and confirm it is stopped. Back up the current
Core unit before replacing it. The initial host inspection found a unit that
differed from the old checked-in unit, so inspect the actual file rather than
assuming what is installed.

```bash
cd /opt/senko
install -d -o root -g root -m 0700 /etc/senka
cp --no-clobber /etc/systemd/system/senka-core.service /etc/senka/senka-core.service.pre-dbus
systemctl stop senka-core.service
```

If the preserved WAMP release was deployed, stop/disable its router too. Use
this conditional command only for that installed unit; do not touch the host's
ordinary `dbus.service` or `dbus.socket`:

```bash
if systemctl cat senko-router.service >/dev/null 2>&1; then systemctl disable --now senko-router.service; fi
```

Confirm no running process owns the Senko socket before proceeding. A clean
stop should remove it. Investigate stale/live ownership rather than deleting an
active socket. Then prepare the new virtual environment and units:

```bash
uv sync --locked --all-packages --extra memory
install -m 0644 deployment/senko-bus.service /etc/systemd/system/senko-bus.service
install -m 0644 deployment/senka-core.service /etc/systemd/system/senka-core.service
systemd-analyze verify /etc/systemd/system/senko-bus.service /etc/systemd/system/senka-core.service
systemctl daemon-reload
systemctl enable --now senko-bus.service
systemctl enable --now senka-core.service
systemctl is-active senko-bus.service senka-core.service
stat -c '%A %U:%G %n' /run/senko /run/senko/senko.sock
journalctl -u senko-bus.service -u senka-core.service --since '-5 minutes'
ss -lxnp
ss -ltnp
```

The bus service owns the runtime directory; Core does not. It runs unprivileged
with Type=notify, no new privileges, a read-only system view and AF_UNIX-only
address families. The daemon does not activate arbitrary application services.
Applications reconnect automatically, but policy/UID changes require a
coordinated restart because already-authenticated connections may retain grants.
If startup fails, inspect the journal and fix it before continuing.

As `caban`, log out/in after group membership changes, then use an audio-session
terminal:

```bash
id
/opt/senko/.venv/bin/python -m senko_client
```

In another terminal as that same user:

```bash
/opt/senko/.venv/bin/senko status
/opt/senko/.venv/bin/senko microphone
/opt/senko/.venv/bin/senko microphone off
/opt/senko/.venv/bin/senko microphone on
```

Microphone control is direct and should still work if Core is subsequently
stopped. Do not stop a production service merely to demonstrate this without
scheduling that test. For a non-default instance set `SENKO_SOCKET_PATH` in each
component and configure that instance's daemon/socket accordingly.

## Rollback

No rollback is needed for this review worktree: nothing was deployed. To roll
back a **later deployment**, stop Desktop, Core and the private bus, then restore
the previous release, its dependency lock/environment, backed-up Core unit and
that release's router configuration. Never run two protocols against the same
socket. If the previous release was WAMP, its complete code/instructions remain
available at `9ecdd32`; if it was the earlier legacy transport, restore that
actual deployed release instead. Keep API credentials/model/memory state intact.

For an operator restoring the preserved WAMP release, from a separate restored
checkout, after stopping Desktop:

```bash
systemctl stop senka-core.service
systemctl disable --now senko-bus.service
cd /path/to/restored-wamp-release
uv sync --locked --all-packages
.venv/bin/python deployment/patch_autobahn.py
uv sync --project deployment/router --locked
deployment/router/.venv/bin/python deployment/router/patch_crossbar.py
install -m 0644 deployment/senka-core.service /etc/systemd/system/senka-core.service
install -m 0644 deployment/senko-router.service /etc/systemd/system/senko-router.service
systemctl daemon-reload
systemctl enable --now senko-router.service
systemctl enable --now senka-core.service
```

These rollback commands intentionally reference files **in the old release**;
they have been removed from this D-Bus checkout. Restore its private ticket files
and router environment as that release's deployment guide requires before
starting it. Keep a protected backup of those files when upgrading. Start the
matching old Desktop only after the router/Core have started successfully.

## Audit

```bash
uv export --locked --no-emit-workspace --no-hashes -o /tmp/senko-requirements.txt
uvx pip-audit --disable-pip --no-deps -r /tmp/senko-requirements.txt
```

The resolved application tree audit found zero known vulnerabilities in 114
platform-applicable dependencies. See [raw results](audit/application.json).
This does not audit the OS daemon or all system libraries. The inspected daemon
1.16.4 release fixes CVE-2026-120749 and other DoS cases; use supported OS security
updates. No audit finding is ignored or suppressed. Crossbar's ecdsa dependency
and associated advisory are absent from this checkout's application/deployment
requirements. Historical comparisons are in [the report](IPC_REPORT.md).
