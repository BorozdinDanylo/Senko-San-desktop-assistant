# Manual acceptance after deployment

Run the administrator preparation and cutover commands in [README.md](README.md)
first. These instructions are for an operator's later scheduled test; they were
not executed against live services during review. Use the reviewed release at
`/opt/senko`, with Core account `Senka` and desktop account `caban`. Substitute
actual authorized accounts consistently. Do not use the system/session bus.

## Services and Unix socket

From a root shell:

```bash
systemctl is-active senko-bus.service senka-core.service
systemctl show senko-bus.service -p User -p Group -p MainPID -p ActiveState
stat -c '%A %U:%G %n' /run/senko /run/senko/senko.sock
journalctl -u senko-bus.service -u senka-core.service --since '-5 minutes'
ss -lxnp
ss -ltnp
```

Expect `senko-bus:senko-ipc`, directory `0750`, socket `0660`, and no TCP
listener belonging to the private daemon. Core may use outbound network access
for its existing APIs. No ordinary `dbus.service` restart is required.

In `caban`'s logged-in audio-session terminal, after logging in again if group
membership changed:

```bash
id
cd /opt/senko
.venv/bin/python -m senko_client
```

Leave Desktop running. In a second terminal as the same user:

```bash
/opt/senko/.venv/bin/senko status
/opt/senko/.venv/bin/senko microphone
/opt/senko/.venv/bin/senko microphone off
/opt/senko/.venv/bin/senko microphone on
/opt/senko/.venv/bin/senko microphone switch
busctl --address=unix:path=/run/senko/senko.sock call \
  org.senko.Desktop.u"$(id -u)" /org/senko/Desktop org.senko.Desktop1 GetMicrophone
```

The two booleans are requested enablement and actual hardware activity. Missing
hardware can leave activity false even when enabled; check Desktop logs.

## Cross-user access

From a root shell, verify the service account can call the authorized Desktop:

```bash
DESKTOP_UID=$(id -u caban)
sudo -u Senka busctl --address=unix:path=/run/senko/senko.sock call \
  org.senko.Desktop.u"$DESKTOP_UID" /org/senko/Desktop org.senko.Desktop1 GetMicrophone
```

As `caban`, this attempt to own Core must fail with AccessDenied:

```bash
busctl --address=unix:path=/run/senko/senko.sock call \
  org.freedesktop.DBus /org/freedesktop/DBus org.freedesktop.DBus RequestName su org.senko.Core 4
```

For a second **already authorized Core-sharing** desktop account, run its Desktop
in its own login/audio session. As `caban`, substitute that account below; the
call must fail with AccessDenied even though both users can call shared Core:

```bash
OTHER_UID=$(id -u SECOND_AUTHORIZED_ACCOUNT)
busctl --address=unix:path=/run/senko/senko.sock call \
  org.senko.Desktop.u"$OTHER_UID" /org/senko/Desktop org.senko.Desktop1 GetMicrophone
```

Do not grant another user access to shared Core merely for this test. To verify
the full two-user policy, signal isolation and forged-UID rejection without any
host account/group/policy changes, use the isolated real-daemon test instead:

```bash
cd /opt/senko
PYTHONPATH=client/src:core/src:protocol/src \
  unshare --user --map-auto --map-root-user .venv/bin/python tests/dbus_uid_check.py
```

Run that as a regular development/test user with configured subordinate IDs,
`unshare` and `newuidmap`. Expect `PASS: distinct UID ownership, cross-user
control/signal isolation, authorized Core, outsider/forged-UID/anonymous rejection`.

## Audio upload, reply signals and existing Core pipeline

Use a short mono **16 kHz WAV** containing a benign spoken request in the
assistant's configured language. For example, record one with existing audio
tools (if ALSA has the correct capture device):

```bash
arecord -f S16_LE -r 16000 -c 1 -d 5 /tmp/senko-request.wav
```

The following command runs as `caban`. It subscribes to global microphone and
reply-audio signals, uploads the WAV as the existing little-endian float32
contract, and saves the first reply's encoded audio. Core may make paid API
calls and perform assistant actions in response to the spoken request. Keep
other input quiet while testing; replies have no per-utterance identifier.

```bash
cd /opt/senko
.venv/bin/senko microphone off
.venv/bin/python - /tmp/senko-request.wav /tmp/senko-reply.audio <<'PY'
import asyncio
from pathlib import Path
import sys
from typing import Any
import numpy as np
import soundfile as sf
from dbus_fast.aio import MessageBus
from senko_protocol.dbus import (
    BusClient, CORE_NAME, CORE_PATH, CORE_INTERFACE,
    DESKTOP_PATH, DESKTOP_INTERFACE, desktop_name,
)

async def main() -> None:
    source: Path = Path(sys.argv[1])
    output: Path = Path(sys.argv[2])
    samples: np.ndarray
    rate: int
    samples, rate = sf.read(source, dtype="float32")
    if rate != 16000 or samples.ndim != 1 or samples.nbytes > 10 * 1024 * 1024:
        raise ValueError("Use mono 16 kHz audio, at most 10 MiB as float32")
    audio: asyncio.Future[bytes] = asyncio.get_running_loop().create_future()
    def received(data: bytes) -> None:
        if not audio.done():
            audio.set_result(data)
    def microphone(enabled: bool, active: bool) -> None:
        print(f"MicrophoneChanged: enabled={enabled}, active={active}", flush=True)
    async def setup(bus: MessageBus) -> None:
        core_xml: str = f'<node><interface name="{CORE_INTERFACE}"><signal name="AudioOutput"><arg type="ay"/></signal></interface></node>'
        core: Any = bus.get_proxy_object(CORE_NAME, CORE_PATH, core_xml).get_interface(CORE_INTERFACE)
        core.on_audio_output(received)
        desk_xml: str = f'<node><interface name="{DESKTOP_INTERFACE}"><signal name="MicrophoneChanged"><arg type="b"/><arg type="b"/></signal></interface></node>'
        desk: Any = bus.get_proxy_object(desktop_name(), DESKTOP_PATH, desk_xml).get_interface(DESKTOP_INTERFACE)
        desk.on_microphone_changed(microphone)
    connection: BusClient = BusClient(setup)
    connection.start()
    try:
        await connection.wait_ready()
        print(await connection.call(CORE_NAME, CORE_PATH, CORE_INTERFACE, "Status"))
        print(await connection.call(CORE_NAME, CORE_PATH, CORE_INTERFACE, "SubmitAudio", "ay",
                                    [samples.astype("<f4", copy=False).tobytes()], cancellable=True))
        output.write_bytes(await asyncio.wait_for(audio, 120))
        print(f"Saved {output.stat().st_size} reply bytes to {output}")
    finally:
        await connection.stop()

asyncio.run(main())
PY
file /tmp/senko-reply.audio
ffplay -nodisp -autoexit /tmp/senko-reply.audio
```

Desktop should also play the same reply through its normal audio queue. The RPC
acknowledges ingestion, not completion of STT/LLM/TTS. A reply timeout therefore
does not cancel the entire subsequent assistant pipeline. Inspect Core and
Desktop logs for transcription, routing, assistant response and TTS errors.
Then enable the microphone and speak normally to verify the complete hardware
capture/VAD/STT/LLM/TTS/playback path. Ask a benign follow-up referencing the
previous response to check conversation continuity. Check existing memory/tool
flows only with deliberately chosen authorized prompts and configured Codex/API
credentials; `senko status` alone proves IPC availability, not API/GPU health.

## Reconnection and independent control (scheduled test)

Keep Desktop running. From a root shell:

```bash
systemctl stop senka-core.service
sudo -u caban /opt/senko/.venv/bin/senko microphone off
sudo -u caban /opt/senko/.venv/bin/senko microphone on
systemctl start senka-core.service
systemctl restart senko-bus.service
sleep 6
sudo -u caban /opt/senko/.venv/bin/senko status
sudo -u caban /opt/senko/.venv/bin/senko microphone
journalctl -u senko-bus.service -u senka-core.service --since '-5 minutes'
```

Repeat the audio test to verify subscription recovery. Finally stop Desktop
with Ctrl+C and confirm clean audio-device release. Cancellation, exact 16 MiB
transport bodies, concurrent requests, late replies and permission rejection
are exercised without live side effects by the full automated suite:

```bash
cd /opt/senko
PYTHONPATH=client/src:core/src:protocol/src .venv/bin/python -m unittest discover -s tests -v
```

The exact 16 MiB capability applies to general binary RPC/reply audio. The
existing microphone-ingestion business limit remains 10 MiB. No new diagnostic
method or permissive production role is required for these tests.


## Runtime modes and desktop menu

After restarting both Core and Desktop, confirm `senko mode` reports `sleep`,
the tray shows a crescent, no audio devices are open, and Whisper has not loaded
onto the GPU. Use the tray’s right-click menu: “Режим роботи” has Active, Silent,
and Sleep; “Мікрофон” has on/off. Verify mode/icon changes from both the menu and
`senko mode active|silent|sleep`. `senko microphone on` and `senko push-to-talk`
should wake into active; microphone off should leave the runtime mode unchanged.

In active, ask Senko to record a concrete harmless task for later. Switch to
silent: verify no recording/playback/TTS, execution from `/home/Senka/todo.md`,
and a retained completed entry with verified notes. Return to active and ask what
finished; verify reporting precedes removal and referenced tasks are retained.
With an empty/blocked/unchanged list, confirm no repeated model requests.

Ask Senko to delegate a harmless task to Codex and use `runtime_set_mode` to sleep.
Verify Whisper releases GPU memory while Codex continues, its result wakes Senko
into silent, and the result updates todo without speech. Repeat with Codex
completion during active (it must stay active), and test Core/daemon reconnects:
audio devices should close on disconnect and the desktop should follow the
current Core mode after reconnect. Inspect GPU memory, actual device handles,
API usage, and the panel menu on the live machine; offline tests mock these.


While push-to-talk is recording, run `senko microphone off`: the buffered phrase
should be submitted exactly once, recording should stop, and Senko should answer
in active with the microphone off. Repeat using `senko mode silent` and
`senko mode sleep`: the phrase and tool continuations should finish and the entire
spoken reply should play before mode/icon changes. Try an empty recording, a slow
TTS response, and changing the pending target while the reply plays. Selecting
active should cancel the pending transition without reopening the microphone.
