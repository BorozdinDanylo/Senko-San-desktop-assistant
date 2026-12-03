# Private D-Bus migration report

Worktree `/tmp/Senko-San-routing`, branch `feature/routing`. The approved WAMP
preservation commit is **9ecdd32**, message
`feat(ipc): migrate inter-component communication to WAMP`. The D-Bus migration
was reviewed for the authorized local commit. Nothing was pushed, merged, installed in systemd or changed
in the live deployment. Only isolated temporary daemons and rootless test
namespaces were used.

## Result and architectural comparison

Core, Desktop and CLI now use `dbus-fast==5.2.0` with asyncio and an independent
private `dbus-daemon`. All application transport is a filesystem Unix socket at
`/run/senko/senko.sock`; tests/dev instances can override the absolute path.
No system/session bus, TCP listener, WebSocket, component ticket or remote
networking is used. D-Bus owns names, discovery, method export, routing, message
serials, reply correlation and native error messages.

| Concern | Preserved WAMP | D-Bus implementation |
| --- | --- | --- |
| Router | Crossbar controller plus worker | One unprivileged private daemon |
| Client | Autobahn, MessagePack, asyncio | dbus-fast, native typed D-Bus, asyncio |
| Addressing | Procedure URI | Stable service name/path/interface/member |
| Registration | WAMP registration | Native export and well-known name ownership |
| Events | Pub/Sub | Native signals and sender-aware match rules |
| Security | Ticket role per connection | Approved Linux UID boundary and daemon ACLs |
| Same-UID Desktop/CLI/Tray/PTT | Separate ticket roles | Shared permissions, explicitly approved |
| Other users | Role/ticket based | UID-suffixed names and per-UID policy |
| Exact 16 MiB application body | Exceeds RawSocket with envelope | Tested unchanged in RPC and reply-audio signal |
| Cancellation | Native WAMP CANCEL/INTERRUPT | Explicit cancellable business operation/Cancel method |
| Reconnection | Autobahn Component | Small public-API connection/setup supervisor |
| Vendor changes | Two source patches and session workarounds | No installed dependency modifications/private library state |

`org.senko.Core` is stable for local Core or a future local Bridge.
`org.senko.Desktop.u<uid>` identifies each authorized desktop account's service.
CLI controls its own Desktop directly, including when Core is stopped. Core's
microphone helper targets the configured desktop UID; it does not relay CLI
requests. A future Bridge can export Core's same methods/signals without client
changes. No Bridge, Tray, PTT or VPS feature is implemented.

Microphone methods return enabled versus actual hardware activity, and a global
signal follows changes through the independent local event. Local AsyncEvent
systems, queues, STT/LLM/TTS logic and Codex/business identifiers remain. Existing
CLI behavior is preserved, including nonzero exits for connection/provider/error
failures. Signals are live and not replayed; future subscribers initialize by
subscribing then reading state, and repeat after reconnect/provider replacement.

## UID security

The approved boundary is the Linux UID, not application identity within that
account. `configure_dbus.py` resolves explicitly named accounts and generates
policy: only allowlisted UIDs may connect, Core alone owns its service, and each
desktop UID can own/control only its own UID-suffixed Desktop. Desktop state
signals are receive-authorized only for their own UID. Core output is received
by explicitly allowlisted Core-sharing desktop users. Core can control only
those listed Desktop names. Arbitrary names, interfaces and management monitoring
are not allowed; anonymous auth is disabled. Authentication uses kernel Unix
peer credentials, not a caller-provided identity claim.

Adding multiple desktop users explicitly shares the one assistant's Core,
history, reply audio and assistant actions. It does not create per-user private
Core histories. Separate instances are needed for that stronger isolation.
This preserves the existing single-assistant business model without silently
building a multi-tenant Core. UID changes require regenerating/restarting policy.

The runtime directory is owned by the daemon with mode 0750; clients cannot
replace the socket. Native READY notification precedes the unit's chmod to
0660, and systemd service readiness includes that post-start step. The service
runs as `senko-bus`, group `senko-ipc`, with AF_UNIX-only address families,
ProtectSystem=strict, ProtectHome, PrivateTmp and NoNewPrivileges. Core remains
the separate `Senka` account with its existing protected API environment. No
API secrets are given to Desktop/CLI or bus policy generation.

Actual multi-UID testing used an unprivileged user namespace with subordinate
IDs, not host account changes. UID 0 represented Core, UIDs 1 and 2 represented
two desktops, and UID 3 was an outsider. The tests verified Core-to-allowlisted
Desktop calls; denied Desktop ownership of Core/another Desktop; denied cross-
Desktop calls; denied reception of another user's state; denied spoofed Core
signals; allowed real shared Core output; rejected outsider connection,
forged Desktop/Core UID authentication and anonymous authentication.

## Cancellation and connection lifecycle

D-Bus does not cancel remote execution when a local coroutine is cancelled.
Cancellable methods take a fresh random 256-bit capability and a finite deadline.
`Cancel(capability)` cancels/awaits the matching business coroutine before
acknowledging success; native D-Bus correlation is untouched. Capabilities are
not logged or published. Invalid/duplicate capabilities and invalid deadlines
fail explicitly. Up to 256 operations per service are accepted; deadlines are
positive and at most five minutes, with ten seconds as the normal client default.
Daemon reply capacity reserves headroom for cancellation of active work.

Local cancellation/timeouts send Cancel on the original connection and wait up
to two seconds. Work is never replayed on a new connection. Already committed
side effects cannot be undone. If the connection is lost, the service's own
connection cleanup cancels active business operations; if a caller dies without
sending Cancel while the provider remains connected, its finite remote deadline
bounds the work. Immediate cancellation after SIGKILL cannot be guaranteed.
Existing long-running Codex business-task cancellation remains independent.

`BusClient` creates a fresh native connection after missing socket/EOF, restores
exports/name ownership/subscriptions and reports readiness only after setup.
Backoff is 0.1–5 seconds. Auth/policy/duplicate-provider setup errors are terminal
and observed by the existing entry-point supervision. Offline calls fail rather
than being queued. Graceful shutdown cancels outstanding outgoing calls while
connected, waits for service cleanup, then disconnects; Core never owns/removes
the bus socket. Readiness/name ownership/cancellation are verified with actual
processes, not only mocks.

One narrowly scoped application adaptation is explicit: dbus-fast 5.2.0's native
service callback can attempt a late reply after daemon EOF, producing a closed-
descriptor callback exception. `SenkoBus.send` overrides the **public** API to
discard only method returns/errors when disconnected. No vendor file is patched,
no private attribute/request table is used, and connected messages are unchanged.
The active-operation/daemon-loss test captures asyncio errors and verifies this
path. Final review also fixed non-finite timeout validation before caller tracking;
invalid inputs cannot retain the caller as pending work. This guard remains maintenance surface; claiming completely unadapted
stock-library behavior would be inaccurate.

## Payloads and compatibility

Exact **16,777,216-byte** binary RPC and actual reply-audio broadcast were tested
byte-for-byte, with no chunking or compression assumptions. The daemon full
message limit is 32 MiB to leave envelope space. Input/output queue limits are
128 MiB per connection. Large-message and concurrent traffic still have normal
copying/queue costs; idle RAM measurements are not peak-RAM promises.

The existing microphone input business limit remains 10 MiB of little-endian
float32 mono 16 kHz samples. Misaligned/oversize input returns a named error.
Reply audio is opaque encoded bytes with an explicit 16 MiB limit. Oversized
application bodies are rejected without silently changing the connection.
Nested typed variants, binary values, arrays and booleans are tested. D-Bus has
no generic null type; future nullable contracts must specify a typed encoding.
Current application payload contracts fit; arbitrary Python/NumPy objects are
not implicitly serialized. Wire errors now have D-Bus names, not WAMP URIs.

## Dependencies and security audit

The shared application package depends only on `dbus-fast==5.2.0` for IPC.
It declares Python 3.14 support, ships a CPython 3.14 wheel, provides native
asyncio, and has no runtime Python dependencies. The installed application was
synced from uv.lock on Python 3.14.10. dbus-daemon 1.16.4 (host package
1.16.4-1) is supplied by the OS, not a second Python environment. The optional
measurement project adds psutil 7.2.2, not an application dependency.

Removed from application/deployment requirements: Autobahn 26.11.2, explicit
MessagePack 1.2.4, their IPC-only CBOR/cryptography/hyperlink/txaio/ujson dependency
entries, and the complete isolated Crossbar 26.11.1/Twisted/XBR environment/lock.
Other business dependencies such as ormsgpack remain when required by existing
application packages. The old router's ecdsa 0.19.2 advisory
CVE-2024-23342 / GHSA-wj6h-64fc-37mp is absent from the current requirements.

pip-audit 2.10.1 reported **zero known vulnerabilities in 114 platform-applicable
application dependencies**, with no ignored findings. [Raw audit](audit/application.json).
`uv pip check` reports all 117 installed application/workspace packages compatible.
The isolated measurement project's two packages also had zero known findings.
The audit does not cover every host/system library. The official daemon 1.16.4
release fixes CVE-2026-120749 and other DoS cases; use supported distribution
security updates or equivalent backports. There is no blanket vulnerability-free
claim for the native OS installation.

## Measured resources

Three starts on the same host as the previous router benchmark. Each probe waits
for authenticated readiness, disconnects, settles five seconds, then samples
approximately fifteen idle seconds. No application clients remain attached.
Measurement Python processes are excluded. Compare one D-Bus daemon with both
Crossbar controller and worker. Results are not actual systemd boot-time or
cold-cache measurements.

| Mean | Preserved Crossbar | Final private D-Bus policy |
| --- | ---: | ---: |
| RSS | 270.44 MiB | 4.107 MiB |
| PSS | 217.67 MiB | 0.893 MiB |
| USS | 197.99 MiB | 0.565 MiB |
| Idle CPU, fraction of one core | 0.00% measured | 0.00% measured |
| Spawn to authenticated readiness | 1.7605 s | 0.00615 s |

Startup detection polls every five milliseconds, which contributes to the
roughly six-millisecond D-Bus result. PSS apportions shared pages; summed RSS
counts sharing more than once. Zero measured CPU means no observed tick change
with 10 ms accounting granularity, not literally zero CPU. PSS varies with what
other host processes share. Throughput, tail latency, peak buffering and long-
running loaded resource behavior were not benchmarked. [Raw samples](../evaluation/dbus/measurements.json).

## Tests and checks

**82 tests passed in 6.487 seconds, zero skipped tests**, with no failing
assertions or unhandled asyncio callback errors. Coverage includes:

- Real daemon, multiple simultaneous clients, 50 concurrent RPCs, native discovery,
  named error propagation, duplicate-name rejection and provider replacement.
- Bidirectional Core/Desktop calls, actual CLI subprocess with Core absent,
  existing CLI tests, local event integration and exact byte/audio formats.
- Two global microphone-state subscribers, idempotent controls, invalid actions,
  unavailable hardware, later activation and closing the mocked device.
- Exact 16 MiB RPC/actual audio signal, oversize rejection and nested variants.
- Explicit acknowledged remote cancellation (including repeated cancellation
  without interrupting asynchronous cleanup), local timeout, independent service
  deadline, caller/provider shutdown, pending calls and jobs on daemon loss.
- Initial connection retry, offline and immediate shutdown, daemon restart,
  re-export/name recovery and restored audio subscriptions; SIGINT/SIGTERM cleanup.
- Generated UID policy, real distinct-UID name/control/signal isolation,
  forged-UID/anonymous rejection, private file generation/no overwrite/symlinks.
- Native daemon READY notification, socket mode 0660, no TCP listeners owned by
  application/daemon, and capture of unhandled asyncio callback errors.

Equivalent WAMP behavior tests were adapted, not discarded to avoid failures.
Ticket-specific provisioning/role tests were replaced with UID policy/auth tests
according to the explicit approval. Vendor-patching tests were removed with the
patches and replaced by native readiness/policy provisioning tests. Test count
increased relative to the 77-test WAMP preservation checkpoint. No unrelated
business logic or storage behavior was refactored.

Both root/evaluation uv lock checks, dependency compatibility, systemd-analyze
verify for the actual prepared unit paths and git diff --check pass. Systemd
verification is read-only and did not install/start units. The daemon's real
NOTIFY_SOCKET behavior was separately tested with a temporary datagram socket.

## Added/removed code and maintenance

Added `senko_protocol/dbus.py` (native contracts/lifecycle/business cancellation),
Core/Desktop ServiceInterface exports, UID-scoped CLI calls, generated policy,
`senko-bus.service`, real-daemon fixtures/integration/deployment/multi-UID tests,
updated contracts/shutdown/deployment docs, current audit and measurement tool.

Removed `senko_protocol/wamp.py`, WAMP component adapters/imports/dependencies,
Crossbar configuration/uv environment/lock/systemd unit, ticket generation,
both vendor patch scripts, session compatibility workarounds, old router audits,
outdated WAMP deployment/report docs and the superseded feasibility prototype.
Historical comparison/rollback instructions remain intentionally. Local event
systems and application business IDs remain.

This is a moderate IPC migration, not merely a dependency rename. Typed native
interfaces and UID security simplify deployment and remove router Python/vendor
patch maintenance. Remote cancellation and reconnection are now small, explicit
application responsibilities; native routing/correlation/name ownership remain
in D-Bus. The public late-reply guard and contract versioning need regression
tests on future dbus-fast upgrades. No delivery estimate or guarantee is made
for future features or a remote Bridge.

## Deployment, rollback and remaining verification

[Exact administrator preparation, cutover, verification and rollback commands](README.md)
and [cross-user, microphone, audio and Core acceptance commands](MANUAL_TESTS.md)
are provided for review. No command in that guide was applied to the live host.
Rollback refers to a restored previous release, including 9ecdd32 if appropriate;
obsolete patch/router files are not retained in the new runtime merely to make
rollback commands executable in the wrong checkout.

Unverified: actual live systemd startup/restart under the dedicated host accounts
and complete hardening, host group membership/audio-session setup, real
microphone/speaker/GPU execution, paid API and authenticated Codex sessions.
Cross-UID enforcement itself was exercised with real kernel UIDs in a rootless
namespace; that is not a test of the host's eventual Senka/caban account setup.
SIGKILL cannot provide graceful cleanup or immediate remote cancellation, events
are not retained, and completed effects cannot be rolled back by cancellation.
No remote transport, Bridge, Tray, PTT implementation or multi-tenant Core was
introduced.

Primary references: [dbus-fast API](https://dbus-fast.readthedocs.io/en/latest/message-bus/aio-message-bus.html),
[D-Bus policy](https://dbus.freedesktop.org/doc/dbus-daemon.1.html),
[protocol/authentication/limits](https://dbus.freedesktop.org/doc/dbus-specification.html),
[official daemon releases](https://dbus.freedesktop.org/releases/dbus/).
