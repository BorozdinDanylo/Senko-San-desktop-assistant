# WAMP migration report

Worktree: `/tmp/Senko-San-routing`, branch `feature/routing`, starting at
`967eda6`. Changes are uncommitted. No push, messages to others, systemd install,
service restart, connections to the production socket, account/group changes or live
credential writes were performed.

## Architecture

Previously Core listened on `/run/senko/senko.sock`, decoded custom V1/V2 packet
headers, tracked connected Desktop writers and forwarded CLI commands. Clients
framed packets, assigned UUID request IDs, correlated pending responses and ran
a custom reconnect loop. The old CLI success meant forwarding, not application
of the microphone setting. A new component would have needed custom routing.

Now Crossbar runs independently and owns the same local socket and `senko`
realm. Core, Desktop, each CLI invocation and future event subscribers are
independent ticket-authenticated Autobahn asyncio clients. Native WAMP RPC
handles registration, addressing, errors, request correlation and cancellation.
Native WAMP Pub/Sub broadcasts reply audio and microphone state. Application
traffic uses only MessagePack/RawSocket over a Unix socket.

```mermaid
flowchart LR
    Core[Core WAMP client] <--> Router[Independent Crossbar router]
    Desktop[Desktop WAMP client] <--> Router
    CLI[CLI WAMP client] <--> Router
    Tray[Future Tray subscriber] -.-> Router
```

Desktop registers microphone read/set procedures. CLI talks directly to those
URIs without Core. Core registers audio input/status and can still command the
microphone through its procedure. Reply audio is broadcast to Desktop
subscribers, preserving the previous fan-out behavior. Component-local events,
audio queues, STT/LLM/TTS logic and Codex/business task identifiers remain.
Transport UUIDs and packet-type identifiers are removed. A future Bridge can
provide the same `senko.core.*` contracts without changing clients; none is built.

The shared lifecycle helper starts Autobahn's Component in the existing loop,
reports readiness after registration/subscription acknowledgements, reinstalls
both on every session and supervises failure in the application entry points.
Autobahn handles backoff/reconnect, WAMP calls and CANCEL/INTERRUPT. Calls while
offline fail; side effects/audio are not replayed. Native pending-call cleanup
and cancellation of native invocation tasks run at disconnect. Graceful
shutdown leaves WAMP and stops retrying. Authentication failures are terminal;
unavailable routers retry. Calls default to 10 seconds with native and asyncio
deadlines. See [the contracts](../protocol/README.md) for precise URIs/payloads.

Microphone state exposes both `enabled` and `active`: an enabled recorder may
be retrying an unavailable audio device. Setting and actual device activity
changes trigger a local event, then a global WAMP event. This supports a future
Tray without polling or Desktop modifications. Subscribers initialize by
subscribing then reading state, and repeat after reconnect. Events are not retained.

## Removed code and new files

Removed the complete `core/src/server/` tree, including custom connector factory,
Unix listener, writer/session sets, command forwarding and response framing.
Removed `client/src/conection/`, `senko_client/unix_socket_client.py`, the Desktop
command-dispatch queue/worker, shared transport Header/Request/Response models,
Version/DataType/Commands packet enums and transport-specific tests. Business
`MicrophoneActions` stays. Real WAMP tests replace the old socket lifecycle tests.

New component adapters are `core/src/core/ipc.py` and
`client/src/senko_client/ipc.py`; shared contracts/lifecycle are in
`protocol/src/senko_protocol/wamp.py`. CLI uses native procedure calls.

New deployment assets:

- `router/config.json`: one Unix RawSocket endpoint, realm and exact URI ACLs.
- `router/pyproject.toml`, `.python-version`, `uv.lock`: isolated router environment.
- `senko-router.service`: unprivileged independent router, notify readiness,
  router-owned runtime/state directories and `AF_UNIX` restriction.
- Updated `senka-core.service`: router startup ordering, shared socket group,
  private Core ticket, no ownership/removal of the runtime socket directory.
- `generate_wamp_tickets.py`: distinct 256-bit secrets, private files, no overwrite.
- `patch_autobahn.py` and `router/patch_crossbar.py`: required version/source-checked
  vendor fixes, atomic replacement that preserves uv's cache hardlinks.
- `audit/*.json`: complete machine-readable dependency audit results.

Exact preparation, credential, cutover, verification and rollback commands are
in [deployment/README.md](README.md). They have not been applied to the live host.

## Dependencies and compatibility

Application: Python 3.14+, Autobahn **26.11.2**, MessagePack **1.2.4**. Crossbar
**26.11.1** runs in a separate Python **3.12** uv project, including Twisted and
its other transitive dependencies. Tests used CPython 3.14.10/3.12.16 on Linux
x86_64. The root lockfile also upgrades three vulnerable transitive packages:
certifi **2026.11.20**, filelock **4.3.2**, setuptools **84.2.1**.

Unmodified upstream releases were not sufficient:

1. Crossbar probes a TCP port for Unix endpoints. Its pinned source is patched
   to select ports only for TCP, allowing strict `AF_UNIX` operation. The inspected
   26.10.1 and 25.12.1 releases have the same issue.
2. Autobahn can send an invocation error after disconnection. Its pinned error
   path is guarded like its existing success path. `LocalSession` also restores
   native request cleanup, cancels native invocation futures and defers close
   until Component has received its leave notification. Its native request tables
   and reconnect loop are used, not duplicated.
3. Crossbar's shorthand Unix endpoint defaults to mode `0666`, overriding umask.
   The configuration uses the standard Twisted Unix endpoint string with explicit
   `mode=660`. Router directory mode `0750` prevents clients replacing the socket.
4. WAMP timeout serialization requires integer milliseconds despite the selected
   Autobahn type API's seconds description; application deadlines are converted.

The fixes are part of deployment preparation, not automatic live patching. They
must be reapplied when dependencies are replaced, and reconsidered before an
upgrade. They were not submitted upstream. Crossbar internally uses WebSocket
framing over controller/worker process pipes; application connections have no
WebSocket traffic or listener.

Microphone bytes remain little-endian float32, mono, 16 kHz, with the existing
10 MiB input allowance. WAV/encoded reply bytes round-trip unchanged. Standard
MessagePack payload types work, including nested dictionaries and binary values;
arbitrary Python objects/NumPy arrays require explicit wire representation.

**Message-limit compatibility exception:** RawSocket's 16 MiB limit applies to
the entire encoded WAMP message, so reply bodies at the legacy exact 16 MiB
body-only ceiling no longer fit one message. The 10 MiB input allowance fits
unchanged. Oversized messages are rejected without disconnecting the client;
no custom chunk protocol or legacy framing is retained. The transport limit
is also described in the [Crossbar RawSocket reference](https://crossbario.readthedocs.io/en/stable/RawSocket-Transport.html).

## Security audit

Audited full platform-applicable exports using pip-audit **2.10.1** on
**2026-12-01**, without ignored findings. Application: **120 dependencies, zero
known vulnerabilities** after the three transitive upgrades. Router: **139
dependencies, one distinct unfixed advisory**, reported twice by the database:

`ecdsa 0.19.2`: **CVE-2024-23342 / GHSA-wj6h-64fc-37mp / PYSEC-2026-1325**.
P-256 signing, key generation and ECDH have a timing side channel; verification
is unaffected. No fixed version is available/planned. Crossbar's dependency
tree includes it, although configured WAMP ticket authentication does not use
that signing scheme. This reduces applicability, not the presence of the finding.
The router audit returns nonzero. No dependency was silently removed or finding
suppressed. Raw results: [application](audit/application-2026-12-01.json),
[router](audit/router-2026-12-01.json).

Production anonymous auth is disabled. Tickets map to separate exact-action
roles. CLI cannot register providers, submit audio, subscribe to reply audio,
publish microphone state or call management methods. Shared group membership
permits socket connection only; users cannot read router credential files or
replace its socket. Production logging must not enable upstream debug paths
that can include ticket data. No TCP, TLS or remote transport is configured.

## Verification

The complete suite was run in the locked worktree application environment,
with the independently locked/patched Crossbar environment. A normal copy-based
sync first hit the temporary filesystem's quota while copying existing CUDA
libraries. Installation was then completed using cache symlinks for those large
packages and a separate **copy** of Autobahn before patching it. `uv pip check`
confirmed all 123 installed application/workspace packages are compatible.
No other checkout's application environment was modified.

Final result: **77 tests passed in 37.578 seconds, zero skipped tests**.
The WAMP test module includes ten real-router tests and the signal lifecycle test;
three additional deployment tests cover credentials and vendor-patch safeguards.
Integration coverage uses actual Crossbar processes and temporary Unix sockets,
including:

- Multiple clients, bidirectional Core/Desktop RPC and 50 concurrent calls.
- A real CLI subprocess controlling Desktop while Core is absent.
- Broadcast events to two independent subscribers, idempotent microphone settings,
  unavailable hardware state, later hardware activation and device close.
- Exact 10 MiB binary echo, binary/nested payloads, native oversized-message
  rejection and actual Core audio input/output adapters.
- Application errors, missing procedures, timeouts, caller cancellation,
  pending requests on router loss and callee shutdown cancelling invocation tasks.
- Initial connection failure/retry, router restart, recovered procedure registration
  and subscriptions, offline shutdown and repeated graceful stop.
- Invalid-ticket and anonymous-login rejection; denied call/register/publish/
  subscribe/management access under the production ACLs.
- Actual socket mode `0660` and `/proc` inspection showing no TCP listeners owned
  by the test router, workers or application process.
- SIGINT/SIGTERM cleanup, private distinct credential generation, overwrite/symlink
  refusal and patch idempotence/version checks/cache hardlink preservation.

Both uv lock checks and `git diff --check` pass. `systemd-analyze verify` passes
with the router executable path adjusted only in a temporary unit copy to the
checkout's router installation. The untouched production-path unit validation
reports that `/opt/senko/deployment/router/.venv/bin/crossbar` is not installed yet.

The full test run emits two SQLite unclosed-connection ResourceWarnings; it has
no failing assertions or unhandled WAMP asyncio callback errors. No unrelated
history/storage code was changed.

## Unverified deployment behavior

No live systemd startup/restart, production account/group ownership, actual
cross-user connection, installed `Type=notify` hardening or `/opt` installation
was exercised. Correct mode/group access is prepared and socket mode is tested,
but the administrator must verify host ownership and log in again after changing
group membership. The sandbox could not query installed systemd service state.

Real microphone/speaker hardware, GPU execution, paid API behavior and authenticated
Codex sessions were not exercised; relevant business tests mock them. No remote
Core, Bridge or VPS functionality is implemented. Full application deployment
still needs the existing API environment, memory paths and model caches.
