"""Local WAMP configuration and integration with the application's asyncio loop.

Autobahn owns transports, retries, sessions, RPC correlation and cancellation.
Only application readiness and resource ownership are tracked here.
"""

import asyncio
from collections.abc import Awaitable, Callable
import math
import os
from pathlib import Path
from typing import Any

from autobahn.asyncio.component import Component
from autobahn.asyncio.wamp import ApplicationSession, Session
from autobahn.wamp.exception import ApplicationError, TransportLost
from autobahn.wamp.types import CallOptions, CloseDetails, SessionDetails

from senko_protocol.path import SOCKET_PATH


REALM: str = "senko"
MAX_MESSAGE_SIZE: int = 16 * 1024 * 1024
AUDIO_INPUT: str = "senko.core.audio.submit"
AUDIO_OUTPUT: str = "senko.core.audio.output"
CORE_STATUS: str = "senko.core.status"
MICROPHONE_GET: str = "senko.desktop.microphone.get"
MICROPHONE_SET: str = "senko.desktop.microphone.set"
MICROPHONE_CHANGED: str = "senko.desktop.microphone.changed"

type SessionSetup = Callable[[ApplicationSession], Awaitable[None]]


class LocalSession(Session):
    def on_leave(self, details: CloseDetails) -> None:
        # Notify Component of GOODBYE/ABORT before RawSocket closes. Otherwise
        # its connection_lost callback wins and hides authentication errors.
        asyncio.get_running_loop().call_later(0, self.disconnect)

    async def on_disconnect(self) -> None:
        # Component's authenticated Session overrides this base cleanup with a
        # no-op in Autobahn 26.11.2. Keep native pending-request cleanup.
        ApplicationSession.onDisconnect(self)
        # Cancel Autobahn's native invocation tasks; do not keep another
        # request table. Its error-result transport guard is installed by
        # deployment/patch_autobahn.py for this pinned release.
        tasks: list[asyncio.Future[Any]] = [
            invocation.on_reply for invocation in self._invocations.values()
        ]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


class WampClient:
    def __init__(
        self,
        identity: str,
        setup: SessionSetup | None = None,
        *,
        socket_path: Path | None = None,
        ticket: str | None = None,
    ) -> None:
        config_home: Path = Path(os.environ.get("XDG_CONFIG_HOME", str(Path.home() / ".config")))
        credential_file: Path = Path(os.environ.get(
            "SENKO_WAMP_TICKET_FILE", str(config_home / "senko" / f"{identity}.ticket"),
        ))
        credential: str = ticket if ticket is not None else credential_file.read_text().strip()
        if not credential:
            raise RuntimeError("WAMP ticket file is empty")

        self._closing: bool = False
        self.component: Component = Component(
            realm=REALM,
            transports=[{
                "type": "rawsocket",
                "url": f"rs://unix:{socket_path or SOCKET_PATH}",
                "endpoint": {"type": "unix", "path": str(socket_path or SOCKET_PATH)},
                "serializer": "msgpack",
                "options": {"max_message_payload_size": MAX_MESSAGE_SIZE},
                "max_retries": -1,
                "initial_retry_delay": 0.5,
                "max_retry_delay": 5,
            }],
            authentication={"ticket": {"authid": identity, "ticket": credential}},
            session_factory=LocalSession,
            is_fatal=self._is_fatal,
        )
        self.session: ApplicationSession | None = None
        self.ready: asyncio.Event = asyncio.Event()
        self._running: asyncio.Future[None] | None = None
        self._setup: SessionSetup | None = setup
        self.component.on_join(self._joined)
        self.component.on_leave(self._left)
        self.component.on_disconnect(self._disconnected)

    def _is_fatal(self, error: BaseException) -> bool:
        return self._closing or isinstance(error, ApplicationError) and error.error in {
            "wamp.error.not_authorized", "wamp.error.authentication_failed",
            "wamp.error.no_such_realm",
        }

    async def _joined(self, session: ApplicationSession, details: SessionDetails) -> None:
        if self._closing:
            session.disconnect()
            return
        try:
            if self._setup is not None:
                await self._setup(session)
        except BaseException:
            session.disconnect()
            raise

        if session.is_attached():
            self.session = session
            self.ready.set()

    def _left(self, session: ApplicationSession, details: CloseDetails) -> None:
        if self.session is session:
            self.ready.clear()
            self.session = None

    def _disconnected(self, session: ApplicationSession, was_clean: bool) -> None:
        if self.session is session:
            self.ready.clear()
            self.session = None

    def start(self) -> None:
        if self._running is None:
            self._closing = False
            self._running = self.component.start(asyncio.get_running_loop())

    async def wait_closed(self) -> None:
        if self._running is None:
            raise RuntimeError("WAMP component has not started")
        await asyncio.shield(self._running)

    async def wait_ready(self, timeout: float = 10) -> ApplicationSession:
        if self._running is None:
            raise RuntimeError("WAMP component has not started")

        waiter: asyncio.Task[bool] = asyncio.create_task(self.ready.wait())
        try:
            async with asyncio.timeout(timeout):
                await asyncio.wait((waiter, self._running), return_when=asyncio.FIRST_COMPLETED)
                if self._running.done():
                    await self._running
                    raise TransportLost("WAMP component stopped")
                if self.session is None:
                    raise TransportLost("WAMP session disconnected")
                return self.session
        finally:
            waiter.cancel()
            await asyncio.gather(waiter, return_exceptions=True)

    async def call(self, uri: str, *args: Any, timeout: float = 10) -> Any:
        # Do not queue or replay side effects while disconnected.
        session: ApplicationSession | None = self.session
        if session is None or not session.is_attached():
            raise TransportLost("WAMP session is not ready")
        async with asyncio.timeout(timeout):
            # WAMP's on-wire timeout is an integer number of milliseconds.
            options: CallOptions = CallOptions(timeout=max(1, math.ceil(timeout * 1000)))
            return await session.call(uri, *args, options=options)

    async def stop(self) -> None:
        running: asyncio.Future[None] | None = self._running
        if running is None:
            return
        self._closing = True
        try:
            async with asyncio.timeout(5):
                if not running.done():
                    await self.component.stop()
                # RawSocket close notification may race GOODBYE's leave event
                # in Component 26.11.2. is_fatal prevents retry during stop.
                await asyncio.gather(asyncio.shield(running), return_exceptions=True)
        finally:
            self.session = None
            self.ready.clear()
            self._running = None
            if not running.done():
                running.cancel()
            await asyncio.gather(running, return_exceptions=True)
