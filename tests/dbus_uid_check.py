# Перевіряємо права клієнтів із різними UID на приватній шині.

"""Run in a rootless multi-UID user namespace; never modifies host accounts."""

import asyncio
import json
import os
from pathlib import Path
import sys
import tempfile
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from dbus_fast import Message
from dbus_fast.aio import MessageBus
from dbus_fast.auth import AuthAnonymous, AuthExternal
from dbus_fast.service import ServiceInterface, method, signal

from deployment.configure_dbus import bus_config
from senko_protocol.dbus import (
    CORE_NAME,
    CORE_PATH,
    CORE_INTERFACE,
    DESKTOP_PATH,
    DESKTOP_INTERFACE,
    checked_call,
    desktop_name,
    request_name,
)


class DesktopProbe(ServiceInterface):
    def __init__(self) -> None:
        super().__init__(DESKTOP_INTERFACE)

    @method()
    def Marker(self) -> 'u':
        return os.getuid()


class CoreProbe(ServiceInterface):
    def __init__(self) -> None:
        super().__init__(CORE_INTERFACE)

    @method()
    def Status(self) -> 's':
        return "ready"

    @signal()
    def AudioOutput(self, data: bytes) -> 'ay':
        return data


async def agent(path: Path, rejected: bool) -> None:
    if rejected:
        results: list[bool] = []
        for auth in (
            AuthExternal(),
            AuthExternal(uid=1),
            AuthExternal(uid=0),
            AuthAnonymous(),
        ):
            bus: MessageBus = MessageBus(
                bus_address=f"unix:path={path}", auth=auth, auth_timeout=1
            )
            try:
                await asyncio.wait_for(bus.connect(), 2)
                results.append(False)
            except Exception:
                results.append(True)
            finally:
                bus.disconnect()

        print(json.dumps({"denied": results}), flush=True)
        return
    bus = await MessageBus(
        bus_address=f"unix:path={path}", auth_timeout=2
    ).connect()
    bus.export(DESKTOP_PATH, DesktopProbe())
    await request_name(bus, desktop_name())
    counts: dict[str, int] = {"desktop": 0, "core": 0}

    def received(message: Message) -> None:
        if (
            message.interface == DESKTOP_INTERFACE
            and message.member == "MicrophoneChanged"
        ):
            counts["desktop"] += 1
        elif (
            message.interface == CORE_INTERFACE
            and message.member == "AudioOutput"
        ):
            counts["core"] += 1

    bus.add_message_handler(received)

    for interface in (CORE_INTERFACE, DESKTOP_INTERFACE):
        await checked_call(
            bus,
            Message(
                destination="org.freedesktop.DBus",
                path="/org/freedesktop/DBus",
                interface="org.freedesktop.DBus",
                member="AddMatch",
                signature="s",
                body=[f"type='signal',interface='{interface}'"],
            ),
        )
    print(json.dumps({"ready": os.getuid()}), flush=True)

    try:
        while line := await asyncio.to_thread(sys.stdin.readline):
            command: str = line.strip()
            if command == "probe":
                allowed: list[Any] = await checked_call(
                    bus,
                    Message(
                        destination=CORE_NAME,
                        path=CORE_PATH,
                        interface=CORE_INTERFACE,
                        member="Status",
                    ),
                )
                errors: list[str] = []
                for name in (CORE_NAME, desktop_name(2)):
                    try:
                        await request_name(bus, name)
                        errors.append("ALLOWED")
                    except Exception as error:
                        errors.append(
                            str(getattr(error, "type", type(error).__name__))
                        )

                try:
                    await checked_call(
                        bus,
                        Message(
                            destination=desktop_name(2),
                            path=DESKTOP_PATH,
                            interface=DESKTOP_INTERFACE,
                            member="Marker",
                        ),
                    )
                    errors.append("ALLOWED")
                except Exception as error:
                    errors.append(
                        str(getattr(error, "type", type(error).__name__))
                    )

                print(
                    json.dumps({"core": allowed, "denied": errors}), flush=True
                )
            elif command == "signals":
                await bus.send(
                    Message.new_signal(
                        DESKTOP_PATH,
                        DESKTOP_INTERFACE,
                        "MicrophoneChanged",
                        "bb",
                        [True, True],
                    )
                )
                await bus.send(
                    Message.new_signal(
                        CORE_PATH,
                        CORE_INTERFACE,
                        "AudioOutput",
                        "ay",
                        [b"spoof"],
                    )
                )
                print(json.dumps({"sent": True}), flush=True)
            elif command == "counts":
                print(json.dumps(counts), flush=True)
            elif command == "stop":
                break
    finally:
        bus.disconnect()
        await bus.wait_for_disconnect()


async def verify() -> None:
    assert os.getuid() == 0, (
        "Run via unshare --user --map-auto --map-root-user"
    )
    with tempfile.TemporaryDirectory(prefix="senko-uids-") as directory:
        root: Path = Path(directory)
        root.chmod(0o755)
        socket: Path = root / "bus.sock"
        config: Path = root / "bus.conf"
        config.write_text(bus_config(0, [1, 2], socket))
        daemon: asyncio.subprocess.Process = (
            await asyncio.create_subprocess_exec(
                "dbus-daemon",
                "--nofork",
                "--nopidfile",
                f"--config-file={config}",
                stderr=asyncio.subprocess.PIPE,
            )
        )
        agents: list[asyncio.subprocess.Process] = []
        core: MessageBus | None = None

        try:
            async with asyncio.timeout(5):
                while not socket.exists():
                    if daemon.returncode is not None:
                        raise RuntimeError(
                            (await daemon.stderr.read()).decode()
                        )
                    await asyncio.sleep(0.005)

            core = await MessageBus(
                bus_address=f"unix:path={socket}"
            ).connect()
            service: CoreProbe = CoreProbe()
            core.export(CORE_PATH, service)
            await request_name(core, CORE_NAME)

            async def spawn(
                uid: int, rejected: bool = False
            ) -> asyncio.subprocess.Process:
                process: asyncio.subprocess.Process = (
                    await asyncio.create_subprocess_exec(
                        sys.executable,
                        __file__,
                        "agent",
                        str(socket),
                        "reject" if rejected else "normal",
                        stdin=asyncio.subprocess.PIPE,
                        stdout=asyncio.subprocess.PIPE,
                        stderr=asyncio.subprocess.PIPE,
                        preexec_fn=lambda: os.setuid(uid),
                        env={
                            "PATH": os.environ["PATH"],
                            "PYTHONPATH": os.environ.get("PYTHONPATH", ""),
                            "PYTHONDONTWRITEBYTECODE": "1",
                        },
                    )
                )
                agents.append(process)
                return process

            async def response(
                process: asyncio.subprocess.Process, command: str | None = None
            ) -> dict[str, Any]:
                if command is not None:
                    assert process.stdin is not None
                    process.stdin.write((command + "\n").encode())
                    await process.stdin.drain()
                assert process.stdout is not None
                line: bytes = await asyncio.wait_for(
                    process.stdout.readline(), 5
                )
                if not line:
                    assert process.stderr is not None
                    raise RuntimeError((await process.stderr.read()).decode())
                return json.loads(line)

            first: asyncio.subprocess.Process = await spawn(1)
            second: asyncio.subprocess.Process = await spawn(2)
            assert await response(first) == {"ready": 1}
            assert await response(second) == {"ready": 2}

            for uid in (1, 2):
                assert await checked_call(
                    core,
                    Message(
                        destination=desktop_name(uid),
                        path=DESKTOP_PATH,
                        interface=DESKTOP_INTERFACE,
                        member="Marker",
                    ),
                ) == [uid]
            result: dict[str, Any] = await response(first, "probe")
            assert result["core"] == ["ready"], result
            assert (
                result["denied"]
                == ["org.freedesktop.DBus.Error.AccessDenied"] * 3
            ), result
            await response(first, "signals")
            await asyncio.sleep(0.05)
            assert await response(first, "counts") == {"desktop": 1, "core": 0}
            assert await response(second, "counts") == {
                "desktop": 0,
                "core": 0,
            }
            service.AudioOutput(b"authorized Core")
            await asyncio.sleep(0.05)
            assert await response(second, "counts") == {
                "desktop": 0,
                "core": 1,
            }
            outsider: asyncio.subprocess.Process = await spawn(
                3, rejected=True
            )
            assert await response(outsider) == {
                "denied": [True, True, True, True]
            }

            for process in (first, second):
                assert process.stdin is not None
                process.stdin.write(b"stop\n")
                await process.stdin.drain()

            for process in agents:
                await asyncio.wait_for(process.wait(), 5)
                assert process.returncode == 0

            print(
                "PASS: distinct UID ownership, cross-user control/signal isolation, authorized Core, outsider/forged-UID/anonymous rejection",
                flush=True,
            )
        finally:
            for process in agents:
                if process.returncode is None:
                    process.kill()
                    await process.wait()
            if core is not None:
                core.disconnect()
                await core.wait_for_disconnect()
            if daemon.returncode is None:
                daemon.terminate()
            await daemon.wait()


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "agent":
        asyncio.run(agent(Path(sys.argv[2]), sys.argv[3] == "reject"))
    else:
        asyncio.run(verify())
