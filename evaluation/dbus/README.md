# Private-daemon measurements

The feasibility decision was approved: Linux UIDs are the security boundary and
same-UID components share permissions. The production implementation and full
real-daemon integration tests now live in `protocol/`, `core/`, `client/` and
`tests/`; the earlier standalone feasibility prototype has been removed.

This isolated uv project adds only `psutil` for measurement, alongside the pinned
application D-Bus client. It does not install a daemon or start a live service:

```bash
cd /tmp/Senko-San-routing
uv sync --project evaluation/dbus --locked
uv run --project evaluation/dbus --locked python evaluation/dbus/measure.py
```

`measure.py` uses the real production policy generator through the temporary
daemon fixture. It starts three temporary daemons, probes authenticated
readiness, disconnects, waits five seconds, and samples CPU over fifteen idle
seconds. Python measurement processes are excluded from daemon memory figures.
Startup detection polls every five milliseconds, so the recorded startup time
includes that measurement granularity. No real-time latency guarantees follow.

[Raw samples and historical router comparison](measurements.json).
[Complete migration report](../../deployment/IPC_REPORT.md).
