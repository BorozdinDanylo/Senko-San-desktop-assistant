# Термінал зберігає сеанс оболонки між командами й контролює тривалість
# читання.

"""Lazy persistent terminal; Sleep/shutdown closes only the owned PTY session."""

from core.clock import default_timezone
from tools.types.tool import Tool
from collections.abc import Awaitable, Callable
from pydantic import Field
from typing import Annotated, Any
from uuid import uuid4
import asyncio
import os
import pexpect
import pyte
import shlex


class TerminalTool(Tool):
    timeout: float = 30.0
    rows: int = 30
    cols: int = 120
    process: pexpect.spawn | None = None
    screen_buffer: pyte.Screen | None = None
    stream: pyte.Stream | None = None
    prompt: str = "__SENKO_PROMPT__ "
    output_limit: int = 24 * 1024
    _lock: asyncio.Lock = asyncio.Lock()
    _operation: asyncio.Task[Any] | None = None
    _closing: int = 0

    @classmethod
    async def _blocking[T](cls, callback: Callable[[], T]) -> T:
        """Join creation/close even on cancellation; never leave an unowned thread."""
        # Під час завершення asyncio не скасовує окремо роботу
        # виконавця. Захищаємо очікування, щоб зберегти доступ до
        # результату до завершення операції.
        work: asyncio.Future[T] = asyncio.get_running_loop().run_in_executor(
            None, callback
        )
        cancelled: bool = False
        result: T

        while True:
            try:
                result = await asyncio.shield(work)
                break
            except asyncio.CancelledError:
                if work.done():
                    raise
                cancelled = True

        if cancelled:
            raise asyncio.CancelledError
        return result

    @classmethod
    def _spawn(cls) -> None:
        cls.process = pexpect.spawn(
            "/bin/bash",
            ["--noprofile", "--norc"],
            encoding="utf-8",
            codec_errors="replace",
            echo=False,
            dimensions=(cls.rows, cls.cols),
            env={
                **os.environ,
                "PS1": cls.prompt,
                "PS2": "",
                "PROMPT_COMMAND": "",
                "TERM": "dumb",
                "TZ": default_timezone(),
            },
        )
        cls.process.delaybeforesend = None
        os.set_blocking(cls.process.child_fd, False)

    @classmethod
    async def _ensure_session(cls) -> None:
        if cls.process is not None and not cls.process.isalive():
            await cls._close_session()
        if cls.process is None:
            await cls._blocking(cls._spawn)
            assert cls.process is not None
            cls.screen_buffer = pyte.Screen(cls.cols, cls.rows)
            cls.stream = pyte.Stream(cls.screen_buffer)

            await cls._receive(cls.prompt)
            # Окремий маркер позначає кінець команди. Зберігаємо код
            # виходу для наступного виклику, а для інтерактивного обміну
            # залишаємо звичайне запрошення оболонки.
            await cls._send(
                '__senko_finish() { builtin printf %s "$2"; return "$1"; }\n'
            )
            await cls._receive(cls.prompt)

    @classmethod
    async def _close_session(cls) -> None:
        process: pexpect.spawn | None = cls.process
        cls.process = None
        cls.screen_buffer = None
        cls.stream = None
        if process is not None:
            await cls._blocking(lambda: process.close(force=True))

    @classmethod
    async def close(cls) -> None:
        """Cancel terminal I/O, reap the owned shell and discard emulation buffers."""
        cls._closing += 1
        try:
            operation: asyncio.Task[Any] | None = cls._operation
            if (
                operation is not None
                and operation is not asyncio.current_task()
            ):
                if not operation.cancelling():
                    operation.cancel()
                await asyncio.gather(operation, return_exceptions=True)

            async with cls._lock:
                await cls._close_session()
        finally:
            cls._closing -= 1

    @classmethod
    async def _run(cls, action: Callable[[], Awaitable[str]]) -> str:
        if cls._closing:
            raise ValueError(
                "Terminal session is closing; retry after the mode transition"
            )
        async with cls._lock:
            if cls._closing:
                raise ValueError(
                    "Terminal session is closing; retry after the mode transition"
                )
            cls._operation = asyncio.current_task()

            try:
                async with asyncio.timeout(cls.timeout):
                    await cls._ensure_session()
                    return await action()
            except TimeoutError as error:
                await cls._close_session()
                raise TimeoutError(
                    "Terminal stalled and was closed. Check side effects before retrying. "
                    "The next call starts a fresh shell."
                ) from error
            except BaseException:
                await cls._close_session()
                raise
            finally:
                cls._operation = None

    @classmethod
    @Tool.tool
    async def restart(cls) -> str:
        """Restart a stuck terminal. Drops shell state. Verify prior actions before repeating them."""
        await cls.close()

        async def ready() -> str:
            return "Started a fresh shell."

        return await cls._run(ready)

    @classmethod
    async def _send(cls, text: str) -> None:
        assert cls.process is not None
        data: bytes = text.encode("utf-8")
        offset: int = 0

        while offset < len(data):
            try:
                offset += os.write(
                    cls.process.child_fd, data[offset : offset + 4096]
                )
            except BlockingIOError:
                await asyncio.sleep(0.01)

    @classmethod
    async def _receive(cls, marker: str) -> str:
        """Drain to the completion marker, retaining bounded head and tail text."""
        assert cls.process is not None
        captured: str = ""
        omitted: int = 0
        head: int = cls.output_limit * 2 // 3

        while True:
            try:
                raw: str | bytes = cls.process.read_nonblocking(
                    8192, timeout=0
                )
            except pexpect.TIMEOUT:
                await asyncio.sleep(0.005)
                continue

            captured += (
                raw.decode("utf-8", errors="replace")
                if isinstance(raw, bytes)
                else raw
            )
            end: int = captured.find(marker)
            if end >= 0:
                captured = captured[:end]
            # Маркер може розділитися між читаннями. Навіть за
            # безперервного виводу перевіряємо скасування та ліміт часу.
            excess: int = (
                len(captured)
                - cls.output_limit
                - (len(marker) if end < 0 else 0)
            )
            if excess > 0:
                captured = captured[:head] + captured[head + excess :]
                omitted += excess

            if end >= 0:
                if omitted:
                    warning: str = f"\n[Terminal output abridged: {omitted} characters omitted.]\n"
                    captured = captured[:head] + warning + captured[head:]
                return captured.strip()
            await asyncio.sleep(0)

    @classmethod
    @Tool.tool
    async def command(
        cls, command: Annotated[str, Field(description="Command to execute.")]
    ) -> str:
        """Execute a noninteractive shell command and wait for its completion.

        Use write/read for interactive applications. Shell state persists while
        awake; Sleep resets working directory, variables and interactive programs.
        """

        async def execute() -> str:
            assert cls.process is not None
            # Передаємо багаторядковий сценарій Bash як єдине ціле. Його
            # вивід, зокрема printenv, може містити точну копію
            # запрошення оболонки.
            marker: str = uuid4().hex

            await cls._send(
                f'builtin eval -- {shlex.quote(command)}; __senko_finish "$?" {marker}\n'
            )
            return await cls._receive(marker + cls.prompt)

        return await cls._run(execute)

    @classmethod
    @Tool.tool
    async def read(cls) -> str:
        """Read available terminal output; creates a session on first use."""
        return await cls._run(cls._read)

    @classmethod
    async def _read(cls) -> str:
        assert (
            cls.process is not None
            and cls.stream is not None
            and cls.screen_buffer is not None
        )
        output: str = ""
        # Читаємо обмеженими порціями без блокування, щоб реагувати на
        # скасування й сон навіть за безперервного виводу.
        count: int

        for count in range(256):
            try:
                data: str | bytes = cls.process.read_nonblocking(
                    4096, timeout=0
                )
                output += (
                    data.decode("utf-8", errors="replace")
                    if isinstance(data, bytes)
                    else data
                )
            except pexpect.TIMEOUT, pexpect.EOF:
                break

            await asyncio.sleep(0)

        cls.stream.feed(output)
        return "\n".join(
            line.rstrip() for line in cls.screen_buffer.display
        ).rstrip()

    @classmethod
    @Tool.tool
    async def write(
        cls,
        text: Annotated[
            str, Field(description="Text to write to the terminal")
        ],
    ) -> str:
        """Write to the current interactive session, then read available output."""

        async def execute() -> str:
            await cls._send(text)
            await asyncio.sleep(0.05)
            return await cls._read()

        return await cls._run(execute)
