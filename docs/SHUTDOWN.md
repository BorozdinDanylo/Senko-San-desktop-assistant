# Shutdown and reconnection

Core (`python -m pipeline.main`) and Desktop (`python -m senko_client`) handle
SIGINT and SIGTERM through `run_until_stopped`. Application tasks are cancelled
and awaited; Core also shuts down Codex, HTTP clients and SQLite history.
Desktop stops recording/playback. Both leave WAMP and stop native retries.
Only the independent Crossbar service owns/removes the socket. Stopping Core
does not stop the router or CLI-to-Desktop communication.

Autobahn reconnects after a missing router or a dropped transport, with jittered
backoff capped at five seconds. Every join reinstalls procedures/subscriptions;
readiness means all setup acknowledgements have arrived. Calls while offline
fail immediately. Disconnects fail pending native RPC calls and cancel local
invocations; audio and side effects are not accumulated or automatically replayed.
Calls have a WAMP timeout and asyncio deadline; task cancellation uses WAMP
CANCEL/INTERRUPT. Microphone and reply events are not retained across outages.

Keep Python as the signal recipient (`exec` in shell wrappers, as in `run.sh`).
Allow shutdown time; SIGKILL cannot run application cleanup. See
[deployment](../deployment/README.md) for the required library compatibility fixes.

```bash
PYTHONPATH=client/src:core/src:protocol/src .venv/bin/python -m unittest discover -s tests -p test_wamp_integration.py -v
```

This test starts only temporary Crossbar instances and temporary Unix sockets.
It requires the separately prepared router environment. No installed systemd
service or production socket is touched.
