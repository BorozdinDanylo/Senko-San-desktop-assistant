# Спільний клієнт D-Bus відповідає за з’єднання, строки виконання й
# скасування викликів.

"""Private D-Bus contracts, application lifecycle and business cancellation.

The daemon and dbus-fast own addressing, names, registration, routing and reply
serials. Operation capabilities below cancel business work, not D-Bus messages.
"""

import asyncio
from collections.abc import Awaitable, Callable
import logging
import math
import os
from pathlib import Path
import secrets
from contextvars import ContextVar
from hashlib import sha256
from time import monotonic
from typing import Any
from urllib.parse import quote

from dbus_fast import Message, MessageType, NameFlag, RequestNameReply
from dbus_fast.aio import MessageBus
from dbus_fast.errors import DBusError
from dbus_fast.service import ServiceInterface, method

from senko_protocol.path import SOCKET_PATH


CORE_NAME: str = "org.senko.Core"
CORE_PATH: str = "/org/senko/Core"
CORE_INTERFACE: str = "org.senko.Core1"
DESKTOP_PATH: str = "/org/senko/Desktop"
DESKTOP_INTERFACE: str = "org.senko.Desktop1"
MAX_PAYLOAD_SIZE: int = 16 * 1024 * 1024
MAX_OPERATION_MS: int = 300_000
logger: logging.Logger = logging.getLogger(__name__)

type Setup = Callable[[MessageBus], Awaitable[None]]
type Cleanup = Callable[[], Awaitable[None]]


def desktop_name(uid: int | None = None) -> str:
    return f"org.senko.Desktop.u{os.getuid() if uid is None else uid}"


_sender: ContextVar[str | None] = ContextVar("dbus_sender", default=None)


def track_sender(message: Message) -> None:
    # dbus-fast планує асинхронний метод у контексті диспетчера одразу
    # після публічних обробників. Визначаємо адресу з цього контексту й
    # не довіряємо адресі в тілі повідомлення.
    _sender.set(
        message.sender
        if message.message_type == MessageType.METHOD_CALL
        else None
    )


async def sender_desktop(bus: MessageBus) -> str:
    sender: str | None = _sender.get()
    if not sender:
        raise DBusError("org.senko.Error.Unavailable", "Missing D-Bus sender")
    result: list[Any] = await checked_call(
        bus,
        Message(
            destination="org.freedesktop.DBus",
            path="/org/freedesktop/DBus",
            interface="org.freedesktop.DBus",
            member="GetConnectionUnixUser",
            signature="s",
            body=[sender],
        ),
    )
    # CLI може завершитися відразу після відправлення. Стале ім’я для
    # відповіді належить його клієнту Desktop.
    return desktop_name(result[0])


def socket_path() -> Path:
    return Path(os.environ.get("SENKO_SOCKET_PATH", str(SOCKET_PATH)))


async def request_name(bus: MessageBus, name: str) -> None:
    result: RequestNameReply = await bus.request_name(
        name, NameFlag.DO_NOT_QUEUE
    )
    if result not in (
        RequestNameReply.PRIMARY_OWNER,
        RequestNameReply.ALREADY_OWNER,
    ):
        raise RuntimeError(f"D-Bus name already owned: {name}")


async def checked_call(bus: MessageBus, message: Message) -> list[Any]:
    if not bus.connected:
        raise ConnectionError("Senko bus is disconnected")
    reply: Message | None = await bus.call(message)
    if reply is None:
        raise ConnectionError("Senko bus disconnected before replying")
    if reply.message_type == MessageType.ERROR:
        raise DBusError(
            reply.error_name,
            str(reply.body[0]) if reply.body else "D-Bus error",
        )
    return reply.body


class SenkoBus(MessageBus):
    def send(self, message: Message) -> asyncio.Future[None]:
        # Скасована корутина може завершитися після закриття з’єднання
        # демоном. Бібліотека все одно спробує відповісти. Відкидаємо
        # лише такі відповіді через публічний інтерфейс.
        if not self.connected and message.message_type in (
            MessageType.METHOD_RETURN,
            MessageType.ERROR,
        ):
            completed: asyncio.Future[None] = (
                asyncio.get_running_loop().create_future()
            )
            completed.set_result(None)
            return completed
        sent: asyncio.Future[None] = super().send(message)
        # Під час перезапуску демона dbus-fast може залишити результат
        # надсилання без очікувача. Забираємо помилку навіть після
        # скасування виклику. Повторне очікування все одно підніме
        # початковий виняток.
        sent.add_done_callback(self.finish_send)
        return sent

    @staticmethod
    def finish_send(sent: asyncio.Future[None]) -> None:
        if not sent.cancelled():
            sent.exception()


class OperationService(ServiceInterface):
    """Finite business jobs addressed by unguessable cancellation capabilities."""

    def __init__(self, interface: str) -> None:
        super().__init__(interface)
        self.operations: dict[str, asyncio.Task[Any]] = {}
        self.closing: bool = False

    async def perform[T](
        self,
        operation: str,
        deadline_ms: int,
        work: Callable[[], Awaitable[T]],
    ) -> T:
        if self.closing:
            raise DBusError(
                "org.senko.Error.Unavailable", "Service is closing"
            )
        valid_capability: bool = len(operation) == 64 and all(
            character in "0123456789abcdef" for character in operation
        )
        if not valid_capability or operation in self.operations:
            raise DBusError(
                "org.senko.Error.InvalidOperation",
                "Invalid or duplicate operation capability",
            )
        if not 0 < deadline_ms <= MAX_OPERATION_MS:
            raise DBusError(
                "org.senko.Error.InvalidArgument", "Invalid operation deadline"
            )
        if len(self.operations) >= 256:
            raise DBusError(
                "org.senko.Error.Busy", "Too many active operations"
            )
        task: asyncio.Task[Any] | None = asyncio.current_task()
        assert task is not None
        self.operations[operation] = task

        try:
            async with asyncio.timeout(deadline_ms / 1000):
                return await work()
        except asyncio.CancelledError:
            raise DBusError(
                "org.senko.Error.Cancelled", "Operation cancelled"
            ) from None
        except TimeoutError:
            raise DBusError(
                "org.senko.Error.Timeout", "Operation deadline expired"
            ) from None
        finally:
            self.operations.pop(operation, None)

    @method()
    async def Cancel(self, operation: 's') -> 'b':
        task: asyncio.Task[Any] | None = self.operations.get(operation)
        if task is None:
            return False
        if not task.cancelling():
            task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        return True

    async def close(self) -> None:
        self.closing = True
        tasks: list[asyncio.Task[Any]] = list(self.operations.values())
        for task in tasks:
            if not task.cancelling():
                task.cancel()

        await asyncio.gather(*tasks, return_exceptions=True)
        # Перед від’єднанням даємо бібліотеці виконати обробники
        # результатів і помилок.
        await asyncio.sleep(0)


speech_end: ContextVar[float | None] = ContextVar("speech_end", default=None)


def audio_id(operation: str) -> str:
    return sha256(operation.encode()).hexdigest()[:32]


class BusClient:
    """Supervise public MessageBus instances; never implement another router."""

    def __init__(
        self,
        setup: Setup | None = None,
        cleanup: Cleanup | None = None,
        *,
        path: Path | None = None,
    ) -> None:
        self.path: Path = path or socket_path()
        if not self.path.is_absolute():
            raise ValueError("Senko socket path must be absolute")
        self.setup: Setup | None = setup
        self.cleanup: Cleanup | None = cleanup
        self.bus: MessageBus | None = None
        self.ready: asyncio.Event = asyncio.Event()
        self._worker: asyncio.Task[None] | None = None
        self._calls: set[asyncio.Task[Any]] = set()
        self._stopping: bool = False

    def start(self) -> None:
        if self._worker is None:
            self._stopping = False
            self._worker = asyncio.create_task(self._supervise())

    async def _supervise(self) -> None:
        delay: float = 0.1
        while not self._stopping:
            bus: MessageBus = SenkoBus(
                bus_address=f"unix:path={quote(str(self.path), safe='/')}",
                auth_timeout=3,
            )

            try:
                await bus.connect()
                if self.setup is not None:
                    await self.setup(bus)
                self.bus = bus
                self.ready.set()
                delay = 0.1

                await bus.wait_for_disconnect()
            except (OSError, EOFError) as error:
                logger.info("Senko bus unavailable: %s", error)
            finally:
                self.ready.clear()
                self.bus = None
                # Після закриття каналу цей публічний виклик також
                # позначає завершення як навмисне.
                if not bus.connected:
                    bus.disconnect()
                try:
                    if self.cleanup is not None:
                        cleanup: asyncio.Task[None] = asyncio.create_task(
                            self.cleanup()
                        )
                        try:
                            await asyncio.shield(cleanup)
                        except asyncio.CancelledError:
                            await cleanup
                            raise
                finally:
                    bus.disconnect()
                    if bus.unique_name is not None:
                        try:
                            await asyncio.wait_for(
                                asyncio.shield(bus.wait_for_disconnect()), 3
                            )
                        except OSError, EOFError:
                            pass

            if not self._stopping:
                await asyncio.sleep(delay)
                delay = min(delay * 2, 5)

    async def wait_ready(self, timeout: float = 10) -> MessageBus:
        if self._worker is None:
            raise RuntimeError("Senko bus has not started")
        waiter: asyncio.Task[bool] = asyncio.create_task(self.ready.wait())

        try:
            async with asyncio.timeout(timeout):
                await asyncio.wait(
                    (waiter, self._worker), return_when=asyncio.FIRST_COMPLETED
                )
                if self._worker.done():
                    await self._worker
                    raise ConnectionError("Senko bus stopped")
                if self.bus is None or not self.bus.connected:
                    raise ConnectionError(
                        "Senko bus disconnected during setup"
                    )
                return self.bus
        finally:
            waiter.cancel()
            await asyncio.gather(waiter, return_exceptions=True)

    async def desktops(self) -> list[str]:
        names: list[Any] = await self.call(
            "org.freedesktop.DBus",
            "/org/freedesktop/DBus",
            "org.freedesktop.DBus",
            "ListNames",
        )
        return [
            name for name in names[0] if name.startswith("org.senko.Desktop.u")
        ]

    async def send_signal(
        self, destination: str, member: str, signature: str, body: list[Any]
    ) -> None:
        bus: MessageBus | None = self.bus
        if bus is None or not bus.connected:
            raise ConnectionError("Senko bus is not ready")
        await bus.send(
            Message(
                message_type=MessageType.SIGNAL,
                destination=destination,
                path=CORE_PATH,
                interface=CORE_INTERFACE,
                member=member,
                signature=signature,
                body=body,
            )
        )

    async def wait_closed(self) -> None:
        if self._worker is None:
            raise RuntimeError("Senko bus has not started")
        await asyncio.shield(self._worker)

    async def call(
        self,
        name: str,
        path: str,
        interface: str,
        member: str,
        signature: str = "",
        body: list[Any] | None = None,
        *,
        timeout: float = 10,
        cancellable: bool = False,
    ) -> list[Any]:
        bus: MessageBus | None = self.bus
        if self._stopping or bus is None or not bus.connected:
            raise ConnectionError("Senko bus is not ready")
        if not math.isfinite(timeout) or timeout <= 0:
            raise ValueError("Call timeout must be finite and positive")
        if cancellable and timeout > MAX_OPERATION_MS / 1000:
            raise ValueError("Operation timeout must be at most 300 seconds")
        task: asyncio.Task[Any] | None = asyncio.current_task()
        assert task is not None
        self._calls.add(task)
        operation: str = secrets.token_hex(32)
        if member == "SubmitAudio":
            logging.getLogger(__name__).info(
                "speech_end event=%s monotonic=%.6f detected=%.6f",
                audio_id(operation),
                speech_end.get() or monotonic(),
                monotonic(),
            )
        # Дозволи й строки визначає протокол застосунку. Нумерацію
        # повідомлень та зіставлення відповідей виконує dbus-fast.
        args: list[Any] = list(body or [])

        if cancellable:
            milliseconds: int = math.ceil(timeout * 1000)
            args = [operation, milliseconds, *args]
            signature = "su" + signature

        try:
            async with asyncio.timeout(timeout):
                return await checked_call(
                    bus,
                    Message(
                        destination=name,
                        path=path,
                        interface=interface,
                        member=member,
                        signature=signature,
                        body=args,
                    ),
                )
        except asyncio.CancelledError, TimeoutError:
            if cancellable and bus.connected:
                # Використовуємо тільки поточне з’єднання. На новій шині
                # не скасовуємо й не повторюємо старий виклик.
                try:
                    async with asyncio.timeout(2):
                        await checked_call(
                            bus,
                            Message(
                                destination=name,
                                path=path,
                                interface=interface,
                                member="Cancel",
                                signature="s",
                                body=[operation],
                            ),
                        )
                except OSError, EOFError, DBusError, TimeoutError:
                    logger.warning(
                        "Remote cancellation could not be acknowledged"
                    )
            raise
        finally:
            self._calls.discard(task)

    async def stop(self) -> None:
        worker: asyncio.Task[None] | None = self._worker
        if worker is None:
            return
        self._stopping = True
        calls: list[asyncio.Task[Any]] = list(self._calls)

        for task in calls:
            if not task.cancelling():
                task.cancel()

        await asyncio.gather(*calls, return_exceptions=True)
        if not worker.cancelling():
            worker.cancel()
        await asyncio.gather(worker, return_exceptions=True)
        self._worker = None
        self.ready.clear()
        self.bus = None
