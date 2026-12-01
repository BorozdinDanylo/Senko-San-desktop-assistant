"""Real Crossbar integration tests. No production sockets/services are used.

Prepare deployment/router with uv and apply patch_crossbar.py first.
SENKO_CROSSBAR can select another prepared Crossbar executable.
"""

import asyncio
from collections.abc import Callable
import json
import os
from pathlib import Path
import signal
import sys
import tempfile
from typing import Any, TextIO
import unittest
from unittest.mock import patch

from autobahn.asyncio.wamp import ApplicationSession
from autobahn.asyncio.component import Component
from autobahn.wamp.exception import ApplicationError, TransportLost
from autobahn.wamp.types import PublishOptions
import numpy as np
import sounddevice as sd

from audio.input import Microphone
from core.components.events import Events as CoreEvents
from core.ipc import CoreIPC
from senko_client.components import Events, Queues
from senko_client.ipc import DesktopIPC
from senko_protocol.const import MAX_AUDIO_SIZE
from senko_protocol.lifecycle import run_until_stopped
from senko_protocol.wamp import (
    AUDIO_INPUT, AUDIO_OUTPUT, CORE_STATUS, MICROPHONE_CHANGED,
    MICROPHONE_GET, MICROPHONE_SET, MAX_MESSAGE_SIZE, SessionSetup, WampClient,
)


PROJECT: Path = Path(__file__).resolve().parents[1]
CROSSBAR: Path = Path(os.environ.get(
    "SENKO_CROSSBAR", str(PROJECT / "deployment/router/.venv/bin/crossbar"),
))


@unittest.skipUnless(CROSSBAR.exists(), "Install the isolated Crossbar environment first")
class WampIntegrationTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.loop_errors: list[dict[str, Any]] = []
        loop: asyncio.AbstractEventLoop = asyncio.get_running_loop()
        loop.set_exception_handler(self.record_loop_error)
        self.addCleanup(loop.set_exception_handler, None)
        self.directory: tempfile.TemporaryDirectory[str] = tempfile.TemporaryDirectory(prefix="senko-wamp-")
        self.root: Path = Path(self.directory.name)
        self.socket: Path = self.root / "senko.sock"
        self.log: TextIO = (self.root / "router.log").open("w+")
        self.router: asyncio.subprocess.Process | None = None
        self.clients: list[WampClient] = []
        self.addCleanup(self.directory.cleanup)
        self.addCleanup(self.log.close)
        self.addAsyncCleanup(self.cleanup)
        config: dict[str, Any] = json.loads((PROJECT / "deployment/router/config.json").read_text())
        config["workers"][0]["transports"][0]["endpoint"]["server_string"] = f"unix:{self.socket}:mode=660"
        (self.root / "config.json").write_text(json.dumps(config))
        self.environment: dict[str, str] = {
            **{key: value for key, value in os.environ.items() if key != "PYTHONPATH"},
            **{f"SENKO_{identity.upper()}_TICKET": f"{identity}-test" for identity in ("core", "desktop", "cli", "tray")},
        }
        await self.start_router()

    def record_loop_error(self, loop: asyncio.AbstractEventLoop, context: dict[str, Any]) -> None:
        self.loop_errors.append(context)

    async def start_router(self) -> None:
        self.router = await asyncio.create_subprocess_exec(
            str(CROSSBAR), "start", "--cbdir", str(self.root), "--config", "config.json",
            "--loglevel", "warn", env=self.environment, stdout=self.log, stderr=self.log,
            start_new_session=True, umask=0o007,
        )
        try:
            async with asyncio.timeout(15):
                while not self.socket.exists():
                    if self.router.returncode is not None:
                        raise RuntimeError("Router exited")
                    await asyncio.sleep(0.02)
        except (RuntimeError, TimeoutError):
            self.log.flush()
            self.fail((self.root / "router.log").read_text())

    async def stop_router(self) -> None:
        if self.router is not None and self.router.returncode is None:
            os.killpg(self.router.pid, signal.SIGTERM)
            try:
                await asyncio.wait_for(self.router.wait(), 10)
            except TimeoutError:
                os.killpg(self.router.pid, signal.SIGKILL)
                await self.router.wait()
                raise
        self.router = None

    async def cleanup(self) -> None:
        for client in reversed(self.clients):
            await client.stop()
        await self.stop_router()
        await asyncio.sleep(0)
        self.assertEqual(self.loop_errors, [], self.loop_errors)

    async def connect(self, identity: str, setup: SessionSetup | None = None, *, ticket: str | None = None) -> WampClient:
        client: WampClient = WampClient(
            identity, setup, socket_path=self.socket,
            ticket=ticket if ticket is not None else f"{identity}-test",
        )
        self.clients.append(client)
        client.start()
        await client.wait_ready()
        return client

    async def test_bidirectional_rpc_concurrency_and_binary_payloads(self) -> None:
        async def echo(data: Any) -> Any:
            await asyncio.sleep(0)
            return data

        async def core_setup(session: ApplicationSession) -> None:
            await session.register(echo, AUDIO_INPUT)

        async def desktop_setup(session: ApplicationSession) -> None:
            await session.register(echo, MICROPHONE_SET)

        core: WampClient = await self.connect("core", core_setup)
        desktop: WampClient = await self.connect("desktop", desktop_setup)
        cli: WampClient = await self.connect("cli")
        self.assertEqual(await core.call(MICROPHONE_SET, "off"), "off")
        self.assertEqual(await desktop.call(AUDIO_INPUT, b"binary"), b"binary")
        # CLI talks to Desktop directly; Core can disappear independently.
        await core.stop()
        self.assertEqual(await cli.call(MICROPHONE_SET, {"action": "on"}), {"action": "on"})
        core = await self.connect("core", core_setup)
        payload: bytes = bytes(range(256)) * (MAX_AUDIO_SIZE // 256)
        self.assertEqual(await desktop.call(AUDIO_INPUT, payload), payload)
        with self.assertRaises(ValueError):
            await desktop.call(AUDIO_INPUT, b"x" * MAX_MESSAGE_SIZE)
        results: list[Any] = await asyncio.gather(*(
            desktop.call(AUDIO_INPUT, {"index": index, "binary": b"\x00\xff"})
            for index in range(50)
        ))
        self.assertEqual([result["index"] for result in results], list(range(50)))
        self.assertEqual(await cli.call(MICROPHONE_SET, b"\x00\xff"), b"\x00\xff")

    async def test_real_cli_controls_desktop_without_core(self) -> None:
        async def change(action: str) -> dict[str, bool]:
            return {"enabled": action == "on", "active": False}

        async def setup(session: ApplicationSession) -> None:
            await session.register(change, MICROPHONE_SET)

        await self.connect("desktop", setup)
        # Patch only CLI's fixed socket path in a separate application process;
        # it still uses the real production invoke, auth and Typer command.
        ticket: Path = self.root / "cli.ticket"
        ticket.write_text("cli-test")
        environment: dict[str, str] = {**os.environ, "SENKO_WAMP_TICKET_FILE": str(ticket)}
        process: asyncio.subprocess.Process = await asyncio.create_subprocess_exec(
            sys.executable, "-c",
            "import sys; from pathlib import Path; import senko_protocol.wamp as w; "
            "w.SOCKET_PATH=Path(sys.argv.pop(1)); from senko_client.senko_cli import app; app()",
            str(self.socket), "microphone", "on", env=environment,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        )
        stdout: bytes
        stderr: bytes
        stdout, stderr = await asyncio.wait_for(process.communicate(), 10)
        self.assertEqual(process.returncode, 0, stderr.decode())
        self.assertIn(b"Microphone: on", stdout)

    async def test_initial_connection_retry_and_offline_shutdown(self) -> None:
        await self.stop_router()
        client: WampClient = WampClient("cli", socket_path=self.socket, ticket="cli-test")
        self.clients.append(client)
        client.start()
        await asyncio.sleep(0.1)
        self.assertFalse(client.ready.is_set())
        with self.assertRaises(TimeoutError):
            await client.wait_ready(0.05)
        await self.start_router()
        await client.wait_ready(10)
        await self.stop_router()
        await asyncio.sleep(0.1)
        await client.stop()
        await asyncio.sleep(0.6)
        self.assertIsNone(client._running)
        self.assertFalse(client.ready.is_set())

    async def test_actual_component_audio_adapters(self) -> None:
        received: asyncio.Queue[np.ndarray] = asyncio.Queue()

        async def receive(audio: np.ndarray) -> None:
            await received.put(audio)

        CoreEvents.on_audio_receiving.subscribe(receive)
        self.addCleanup(CoreEvents.on_audio_receiving.unsubscribe, receive)
        with patch.dict(os.environ, {"SENKO_WAMP_TICKET_FILE": str(self.root / "core.ticket")}):
            (self.root / "core.ticket").write_text("core-test")
            core: CoreIPC = CoreIPC()
        self.addAsyncCleanup(core.close)
        core.wamp = await self.connect("core", core.setup)
        desktop: WampClient = await self.connect("desktop")
        data: bytes = np.array([0.0, -0.5, 1.0], dtype="<f4").tobytes()
        await desktop.call(AUDIO_INPUT, data)
        np.testing.assert_array_equal(await received.get(), np.frombuffer(data, dtype="<f4"))
        for invalid in (b"abc", b"\x00" * (MAX_AUDIO_SIZE + 4), "wrong type"):
            with self.assertRaises(ApplicationError) as error:
                await desktop.call(AUDIO_INPUT, invalid)
            self.assertEqual(error.exception.error, "senko.error.invalid_audio")
        self.assertEqual(await (await self.connect("cli")).call(CORE_STATUS), {"status": "ready"})

        output: asyncio.Queue[bytes] = asyncio.Queue()
        assert desktop.session is not None
        await desktop.session.subscribe(output.put, AUDIO_OUTPUT)
        await CoreEvents.on_give_audio.emit(b"RIFF\x00\xffwave")
        self.assertEqual(await asyncio.wait_for(output.get(), 2), b"RIFF\x00\xffwave")

    async def test_microphone_multiple_subscribers_and_hardware_recovery(self) -> None:
        Microphone.singleton = None
        self.addCleanup(setattr, Microphone, "singleton", None)
        microphone: Microphone = Microphone()
        with patch.dict(os.environ, {"SENKO_WAMP_TICKET_FILE": str(self.root / "desktop.ticket")}):
            (self.root / "desktop.ticket").write_text("desktop-test")
            desktop: DesktopIPC = DesktopIPC(microphone)
        self.addAsyncCleanup(desktop.stop)
        self.addAsyncCleanup(microphone.stop_streaming)
        desktop.wamp = await self.connect("desktop", desktop.setup)
        queues: list[asyncio.Queue[dict[str, bool]]] = [asyncio.Queue(), asyncio.Queue()]

        for queue in queues:
            async def subscribe(session: ApplicationSession, target: asyncio.Queue[dict[str, bool]] = queue) -> None:
                await session.subscribe(target.put, MICROPHONE_CHANGED)
            await self.connect("tray", subscribe)

        cli: WampClient = await self.connect("cli")
        self.assertEqual(await cli.call(MICROPHONE_GET), {"enabled": False, "active": False})
        # Enabled changes only once; unavailable hardware is reported inactive.
        with patch("audio.input.sd.InputStream", side_effect=sd.PortAudioError("offline")):
            await cli.call(MICROPHONE_SET, "on")
            for queue in queues:
                self.assertEqual(await asyncio.wait_for(queue.get(), 2), {"enabled": True, "active": False})
            await cli.call(MICROPHONE_SET, "on")
            await asyncio.sleep(0.02)
            self.assertTrue(all(queue.empty() for queue in queues))
            await cli.call(MICROPHONE_SET, "off")
            for queue in queues:
                self.assertEqual(await asyncio.wait_for(queue.get(), 2), {"enabled": False, "active": False})
        # A subsequently available device publishes actual activity, independently
        # of the earlier enabled setting. Disabling closes the device first.
        with patch("audio.input.sd.InputStream") as factory:
            await cli.call(MICROPHONE_SET, "on")
            for queue in queues:
                async with asyncio.timeout(2):
                    while not (await queue.get())["active"]:
                        pass
            self.assertEqual(await cli.call(MICROPHONE_GET), {"enabled": True, "active": True})
            await cli.call(MICROPHONE_SET, "off")
            for queue in queues:
                async with asyncio.timeout(2):
                    while (await queue.get())["enabled"]:
                        pass
            factory.return_value.__exit__.assert_called_once()
        with self.assertRaises(ApplicationError) as error:
            await cli.call(MICROPHONE_SET, "invalid")
        self.assertEqual(error.exception.error, "senko.error.invalid_argument")

    async def test_callee_shutdown_cancels_pending_invocations(self) -> None:
        started: asyncio.Event = asyncio.Event()
        cancelled: asyncio.Event = asyncio.Event()

        async def slow() -> None:
            started.set()
            try:
                await asyncio.Event().wait()
            finally:
                cancelled.set()

        async def setup(session: ApplicationSession) -> None:
            await session.register(slow, MICROPHONE_SET)

        desktop: WampClient = await self.connect("desktop", setup)
        cli: WampClient = await self.connect("cli")
        request: asyncio.Task[Any] = asyncio.create_task(cli.call(MICROPHONE_SET))
        await asyncio.wait_for(started.wait(), 2)
        await desktop.stop()
        await asyncio.wait_for(cancelled.wait(), 2)
        with self.assertRaises(ApplicationError):
            await asyncio.wait_for(request, 2)

    async def test_error_timeout_cancellation_and_disconnect_pending(self) -> None:
        started: asyncio.Event = asyncio.Event()
        cancelled: asyncio.Event = asyncio.Event()

        async def slow() -> None:
            started.set()
            try:
                await asyncio.sleep(30)
            finally:
                cancelled.set()

        async def setup(session: ApplicationSession) -> None:
            await session.register(slow, MICROPHONE_SET)

        await self.connect("desktop", setup)
        cli: WampClient = await self.connect("cli")
        with self.assertRaises(ApplicationError) as missing:
            await cli.call(CORE_STATUS)
        self.assertEqual(missing.exception.error, "wamp.error.no_such_procedure")
        with self.assertRaises((TimeoutError, ApplicationError)):
            await cli.call(MICROPHONE_SET, timeout=0.1)
        await asyncio.wait_for(cancelled.wait(), 2)
        started.clear()
        cancelled.clear()
        request: asyncio.Task[Any] = asyncio.create_task(cli.call(MICROPHONE_SET))
        await asyncio.wait_for(started.wait(), 2)
        request.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await request
        await asyncio.wait_for(cancelled.wait(), 2)
        started.clear()
        request = asyncio.create_task(cli.call(MICROPHONE_SET))
        await asyncio.wait_for(started.wait(), 2)
        await self.stop_router()
        with self.assertRaises((TransportLost, ApplicationError)):
            await asyncio.wait_for(request, 2)
        with self.assertRaises(TransportLost):
            await cli.call(MICROPHONE_GET)

    async def test_reconnect_registration_and_subscription_recovery(self) -> None:
        deliveries: asyncio.Queue[dict[str, bool]] = asyncio.Queue()

        async def setup(session: ApplicationSession) -> None:
            await session.register(lambda: {"enabled": True}, MICROPHONE_GET)

        async def subscribe(session: ApplicationSession) -> None:
            await session.subscribe(deliveries.put, MICROPHONE_CHANGED)

        desktop: WampClient = await self.connect("desktop", setup)
        tray: WampClient = await self.connect("tray", subscribe)
        cli: WampClient = await self.connect("cli")
        before: ApplicationSession | None = desktop.session
        await self.stop_router()
        async with asyncio.timeout(2):
            while desktop.ready.is_set() or tray.ready.is_set() or cli.ready.is_set():
                await asyncio.sleep(0.01)
        await self.start_router()
        await asyncio.gather(*(client.wait_ready(15) for client in (desktop, tray, cli)))
        self.assertIsNot(before, desktop.session)
        self.assertEqual(await cli.call(MICROPHONE_GET), {"enabled": True})
        assert desktop.session is not None
        await desktop.session.publish(MICROPHONE_CHANGED, {"enabled": False}, options=PublishOptions(acknowledge=True))
        self.assertEqual(await asyncio.wait_for(deliveries.get(), 2), {"enabled": False})

    async def test_authentication_and_least_privilege(self) -> None:
        with self.assertRaises((RuntimeError, ApplicationError)):
            await self.connect("cli", ticket="wrong")
        anonymous: Component = Component(
            realm="senko", transports=[{
                "type": "rawsocket", "url": f"rs://unix:{self.socket}",
                "endpoint": {"type": "unix", "path": str(self.socket)},
                "serializer": "msgpack", "max_retries": 0,
            }], is_fatal=lambda error: True,
        )
        with self.assertRaises(RuntimeError):
            await asyncio.wait_for(anonymous.start(asyncio.get_running_loop()), 3)
        cli: WampClient = await self.connect("cli")
        assert cli.session is not None
        operations: list[Any] = [
            cli.session.register(lambda: True, MICROPHONE_SET),
            cli.session.call(AUDIO_INPUT, b"\x00" * 4),
            cli.session.subscribe(lambda value: None, AUDIO_OUTPUT),
            cli.session.publish(MICROPHONE_CHANGED, {}, options=PublishOptions(acknowledge=True)),
            cli.session.call("crossbar.get_status"),
        ]
        for result in await asyncio.gather(*operations, return_exceptions=True):
            self.assertIsInstance(result, ApplicationError)
            self.assertEqual(result.error, "wamp.error.not_authorized")

    async def test_graceful_shutdown_and_no_tcp_listeners(self) -> None:
        client: WampClient = await self.connect("cli")
        self.assertEqual(self.socket.stat().st_mode & 0o777, 0o660)
        # Inspect the test router and its workers, plus this application process.
        assert self.router is not None
        pids: set[int] = {os.getpid(), self.router.pid}
        pending: list[int] = [self.router.pid]
        while pending:
            pid: int = pending.pop()
            for child in Path(f"/proc/{pid}/task/{pid}/children").read_text().split():
                child_pid: int = int(child)
                if child_pid not in pids:
                    pids.add(child_pid)
                    pending.append(child_pid)
        inodes: set[str] = set()
        for pid in pids:
            for descriptor in Path(f"/proc/{pid}/fd").iterdir():
                try:
                    target: str = os.readlink(descriptor)
                except FileNotFoundError:
                    continue
                if target.startswith("socket:["):
                    inodes.add(target[8:-1])
        for table in ("tcp", "tcp6"):
            for line in Path(f"/proc/net/{table}").read_text().splitlines()[1:]:
                fields: list[str] = line.split()
                self.assertFalse(fields[3] == "0A" and fields[9] in inodes, line)
        await client.stop()
        await asyncio.sleep(0.6)
        self.assertFalse(client.ready.is_set())
        self.assertIsNone(client.session)
        self.assertIsNone(client._running)
        await client.stop()


class SignalLifecycleTests(unittest.IsolatedAsyncioTestCase):
    async def test_signals_wait_for_worker_cleanup(self) -> None:
        for signum in (signal.SIGINT, signal.SIGTERM):
            handlers: dict[signal.Signals, Callable[[], None]] = {}
            cleaned: asyncio.Event = asyncio.Event()
            loop: asyncio.AbstractEventLoop = asyncio.get_running_loop()

            async def worker() -> None:
                try:
                    await asyncio.Event().wait()
                finally:
                    await asyncio.sleep(0)
                    cleaned.set()

            with patch.object(loop, "add_signal_handler", side_effect=handlers.__setitem__), patch.object(loop, "remove_signal_handler"):
                task: asyncio.Task[None] = asyncio.create_task(run_until_stopped(worker))
                await asyncio.sleep(0)
                handlers[signum]()
                await asyncio.wait_for(task, 1)
            self.assertTrue(cleaned.is_set())
