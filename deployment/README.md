# WAMP deployment and verification

This migration replaces Core's listener with an independent Crossbar process.
Core, Desktop and each CLI process are authenticated WAMP clients in realm
`senko`. Application traffic is MessagePack/RawSocket over
`/run/senko/senko.sock`; there are no TCP or WebSocket listeners.
[Contracts and payload limits](../protocol/README.md) describe the public URIs.

The inspected installed `/etc/systemd/system/senka-core.service` starts
`/opt/senko/core/src/pipeline/main.py` as `Senka`; it differs from the prior
checked-in unit. The live socket directory/socket were visible, but their
ownership appeared mapped to `nobody:nobody` in the sandbox. The sandbox could
not query systemd state. Confirm real ownership and service state on the host.
No live deployment changes are part of this checkout. Stop the old Desktop
manually before the administrator cutover below; legacy clients are incompatible.

## Required compatibility fixes

The application stays on Python 3.14+ with Autobahn **26.11.2** and MessagePack
**1.2.4**. Crossbar **26.11.1** and all its dependencies are locked in the
independent `deployment/router/uv.lock`, using Python **3.12**. Crossbar/Twisted
are not dependencies of the application. This split was tested with CPython
3.14.10 and 3.12.16 on Linux x86_64.

Two small vendor-source fixes are required after dependency installation:

- `router/patch_crossbar.py` restricts upstream's TCP port-selection block to
  TCP endpoints. Unmodified 26.11.1 probes an unused TCP port even for Unix
  endpoints and cannot run under `RestrictAddressFamilies=AF_UNIX`. The same bug
  was present in the inspected 26.10.1 and 25.12.1 releases.
- `patch_autobahn.py` skips sending a late invocation error after the transport
  has gone, matching Autobahn's existing success-result guard. This prevents
  callback errors when native invocations are cancelled after disconnect.

Both scripts verify the exact package version/source block, refuse unexpected
sources, and are idempotent. Reapply them after `uv sync`, repair or reinstall
if the relevant package was replaced. Do not upgrade these pins without
re-evaluating the fixes and rerunning integration tests. Installed wheel hashes
in uv.lock describe upstream artifacts; the scripts then modify the documented
source blocks. These fixes have not been submitted upstream by this task.
They replace source files atomically, preserving permissions and breaking uv
cache hardlinks. They refuse packages symlinked outside their environment;
install the affected package with `--link-mode copy` in that case.

The application's `LocalSession` uses Autobahn's own pending-request cleanup,
cancels its native invocation futures on disconnect, and defers transport close
until GOODBYE/ABORT has reached Component's lifecycle handlers. These compensate
for the authenticated Session's no-op cleanup and an asyncio RawSocket close
ordering race in 26.11.2; there is no second request table or reconnect loop.
Call deadlines are converted to WAMP integer milliseconds (the library's type
API/documentation accepts seconds but its message constructor requires the wire
integer). The native Component still owns reconnection and registration sessions.

The endpoint is a Twisted **Unix** endpoint string, `unix:...:mode=660`, to set
socket mode explicitly. Crossbar's shorthand `type: unix` uses Twisted's default
`0666`, which overrides the process umask. The outer transport is still WAMP
RawSocket. Crossbar itself uses WebSocket framing over anonymous process pipes
for controller/worker management; this vendor-internal mechanism creates no
network listener and is not used by application components.

## Safe local verification

These commands install only checkout environments and use temporary routers in
integration tests. They do not start a system service or bind the production
socket. Python 3.12 must be available to uv (or install it using `uv python
install 3.12`).

```bash
cd /path/to/Senko-San-routing
uv sync --locked --all-packages
.venv/bin/python deployment/patch_autobahn.py
uv sync --project deployment/router --locked
deployment/router/.venv/bin/python deployment/router/patch_crossbar.py
PYTHONPATH=client/src:core/src:protocol/src .venv/bin/python -m unittest discover -s tests -v
uv lock --check
uv lock --project deployment/router --check
```

`SENKO_CROSSBAR` may
select another separately prepared Crossbar executable for tests. The tests
explicitly remove application PYTHONPATH from the router environment to avoid
mixing Python 3.14 and Python 3.12 extension modules.

## Administrator preparation

Run from an existing root shell only when deploying the reviewed checkout at
`/opt/senko`. These are **instructions**, not actions performed by this task.
Prepare the release in `/opt/senko` using your normal release mechanism first.
Keep the previous code, locks, unit and credentials for rollback. Do not change
ownership of Core memory/model caches or give Desktop Core API credentials.

Install router Python under `/opt`, since the hardened service cannot read
interpreters from home directories. `uv python find` below selects that managed
Python, not the application interpreter.

```bash
cd /opt/senko
UV_PYTHON_INSTALL_DIR=/opt/senko-python uv python install 3.12
SENKO_ROUTER_PYTHON="$(UV_PYTHON_INSTALL_DIR=/opt/senko-python uv python find --managed-python 3.12)"
uv sync --project deployment/router --locked --python "$SENKO_ROUTER_PYTHON"
deployment/router/.venv/bin/python deployment/router/patch_crossbar.py
getent group senko-ipc || groupadd --system senko-ipc
id senko-router || useradd --system --gid senko-ipc --home-dir /var/lib/senko-router --no-create-home --shell /usr/bin/nologin senko-router
usermod -aG senko-ipc Senka
usermod -aG senko-ipc caban
install -d -o root -g senko-ipc -m 0750 /etc/senko-router
install -d -o root -g root -m 0700 /etc/senka
install -d -o root -g senka -m 0750 /etc/senko-core
python3 deployment/generate_wamp_tickets.py /etc/senko-router/credentials
install -o root -g root -m 0600 /etc/senko-router/credentials/tickets.env /etc/senko-router/tickets.env
install -o root -g senko-ipc -m 0640 deployment/router/config.json /etc/senko-router/config.json
install -o Senka -g senka -m 0600 /etc/senko-router/credentials/core.ticket /etc/senko-core/wamp.ticket
install -d -o caban -g "$(id -gn caban)" -m 0700 /home/caban/.config/senko
install -o caban -g "$(id -gn caban)" -m 0600 /etc/senko-router/credentials/desktop.ticket /home/caban/.config/senko/desktop.ticket
install -o caban -g "$(id -gn caban)" -m 0600 /etc/senko-router/credentials/cli.ticket /home/caban/.config/senko/cli.ticket
```

Credential generation refuses an existing destination, including symlinks.
For an upgrade with existing WAMP credentials, preserve them; do not generate or
copy over tickets blindly. Each file contains a distinct 256-bit random secret.
The future Tray ticket stays root-only in the credential directory until a Tray
is deployed. Rotate tickets during a coordinated router/client restart; active
sessions do not automatically reauthenticate. Systemd reads root-only
`tickets.env`; the router receives those secrets in its environment, while each
application receives only its own ticket file. Never run Crossbar with debug
logging in production: upstream diagnostic paths can include ticket material.

`senko-ipc` grants socket access, not all WAMP permissions. `/run/senko` is
router-owned, group `senko-ipc`, mode `0750`; clients cannot replace the socket.
The socket is `0660`. WAMP ticket roles permit only the exact URIs/actions in the
configuration: Core registers input/status, publishes reply audio and may set the
microphone; Desktop registers microphone methods, publishes state, calls input
and subscribes to output; CLI calls status/microphone; future Tray reads state
and subscribes to changes. Anonymous authentication is disabled. Router secrets,
state and runtime ownership are distinct from Core's primary `senka` group.
Core's ticket lives in a separate traversable `/etc/senko-core` directory and
is owned by `Senka`, mode `0600`; `/etc/senka` may remain root-only for the
systemd EnvironmentFile and backups. Even existing members of `senka` cannot
read Core's ticket.

## Cutover (scheduled downtime)

Stop the old Desktop with Ctrl+C and confirm it is stopped. Back up the installed
unit and keep a rollback release. These commands intentionally stop Core and
replace the prepared deployment; run only after review/approval by your operator.
An application uv sync is done while Core is stopped because it replaces its
virtual environment packages.

```bash
cd /opt/senko
cp --no-clobber /etc/systemd/system/senka-core.service /etc/senka/senka-core.service.pre-wamp
systemctl stop senka-core.service
uv sync --locked --all-packages
.venv/bin/python deployment/patch_autobahn.py
install -m 0644 deployment/senko-router.service /etc/systemd/system/senko-router.service
install -m 0644 deployment/senka-core.service /etc/systemd/system/senka-core.service
systemd-analyze verify /etc/systemd/system/senko-router.service /etc/systemd/system/senka-core.service
systemctl daemon-reload
systemctl enable --now senko-router.service
systemctl enable --now senka-core.service
systemctl is-active senko-router.service senka-core.service
stat -c '%A %U:%G %n' /run/senko /run/senko/senko.sock
journalctl -u senko-router.service -u senka-core.service --since '-5 minutes'
ss -lxnp
ss -ltnp
```

If startup fails, inspect the journal and correct the problem before continuing.
Do not remove a socket owned by a running process. No Core `RuntimeDirectory`
remains: only the router manages `/run/senko`, so stopping Core cannot delete the
router socket. Crossbar runs as `senko-router`, with `Type=notify`, a private
state directory and `RestrictAddressFamilies=AF_UNIX`. There are no network
endpoints, management ports, or remote transports in its configuration.

The production Core environment still needs `/etc/senka/core.env` from the
existing deployment. If upgrading an older checkout with credentials in `.env`,
the existing `deployment/migrate_environment.py` remains available; review its
requirements and preserve credentials before running it. This IPC migration
does not execute that helper or rewrite API secrets.

As `caban`, log out/in after the group change, then run in the desktop audio
session:

```bash
id
/opt/senko/.venv/bin/python -m senko_client
```

In another terminal as `caban`:

```bash
/opt/senko/.venv/bin/senko status
/opt/senko/.venv/bin/senko microphone
/opt/senko/.venv/bin/senko microphone off
/opt/senko/.venv/bin/senko microphone on
```

To roll back: stop the new Desktop, Core and router; restore the previous release,
application lock/environment and backed-up Core unit; run `systemctl daemon-reload`
and start the old Core/Desktop. The old Core must be the only owner of the socket.
Leave the new credential files protected for diagnosis or a later retry. Do not
run old and new transports against the same socket simultaneously.

## Dependency audit and verification results

Audit the full platform-applicable resolved dependency trees, not just direct
requirements. `pip-audit` is a verification tool, not an application dependency:

```bash
uv export --locked --no-emit-workspace --no-hashes -o /tmp/senko-app-requirements.txt
uv export --project deployment/router --locked --no-hashes -o /tmp/senko-router-requirements.txt
uvx pip-audit --disable-pip --no-deps -r /tmp/senko-app-requirements.txt
uvx pip-audit --disable-pip --no-deps -r /tmp/senko-router-requirements.txt
```

On 2026-12-01, pip-audit 2.10.1 reported **no known vulnerabilities** in the
120 platform-applicable application dependencies after lockfile updates to
certifi 2026.11.20, filelock 4.3.2 and setuptools 84.2.1. Crossbar's 139 installed
router dependencies have one distinct unfixed finding: **ecdsa 0.19.2,
CVE-2024-23342 / GHSA-wj6h-64fc-37mp / PYSEC-2026-1325**, emitted twice by the
audit database. This is a timing attack against P-256 signing/key generation/ECDH;
verification is unaffected and the package has no planned fix. It is pulled in
by Crossbar's optional-feature dependency tree. This deployment uses WAMP ticket
authentication, not ECDSA authentication/signing; that limits applicability but
does not remove the vulnerable installed dependency. The router audit therefore
returns nonzero. No findings were suppressed. See [the full report](WAMP_REPORT.md).
