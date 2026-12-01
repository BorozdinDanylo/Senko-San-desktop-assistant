# Shutdown and reconnection

Core and Desktop handle SIGINT/SIGTERM through the existing asyncio lifecycle.
Workers are cancelled and awaited; Core also closes Codex, API clients and
history resources. Desktop closes its microphone and player. Neither component
owns/removes the socket: only `senko-bus.service` manages `/run/senko`.

BusClient cancels active outgoing calls while the original connection remains
available, sends explicit remote cancellation and waits for acknowledgement.
Service cleanup cancels/awaits business work before disconnecting. After daemon
loss, local pending calls fail and service jobs are cancelled; no audio or side
effect is replayed. A dead client that cannot send Cancel is bounded by the
remote deadline. Cancellation cannot reverse work that already committed.

A missing/restarted daemon causes a new dbus-fast connection with backoff capped
at five seconds. Exports, ownership and signal matches are recreated before
readiness. Native name-owner changes handle provider restarts without routing
through Core. Signals are live; subscribers should query microphone state after
subscribing/reconnecting or after its provider changes.

Keep Python as the signal recipient (`exec` in wrappers, as in `run.sh`). Allow
cleanup time; SIGKILL cannot run it. Tests use actual private temporary daemons:

```bash
PYTHONPATH=client/src:core/src:protocol/src .venv/bin/python -m unittest discover -s tests -p test_dbus_integration.py -v
```

No production service/socket is used. See [contracts](../protocol/README.md) and
[deployment](../deployment/README.md) for the private daemon and security model.
