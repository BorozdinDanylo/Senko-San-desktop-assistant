# Перевіряємо збереження стану оболонки та завершення команд термінала.

"""Real isolated PTY lifecycle without Codex/API initialization or owner shell state."""

from pathlib import Path
import subprocess
import sys
import textwrap
import unittest


BOOTSTRAP: str = '''
import asyncio, importlib, os, sys, threading, types
from pathlib import Path
from typing import Any
from unittest.mock import patch
package: types.ModuleType = types.ModuleType("tools")
package.__path__ = [str(Path.cwd() / "core/src/tools")]
sys.modules["tools"] = package
spawn: Any
with patch("pexpect.spawn") as spawn:
    from tools.terminal.terminal_tool import TerminalTool
    assert TerminalTool.process is None
    spawn.assert_not_called()
'''


class TerminalLifecycleTests(unittest.TestCase):
    def run_isolated(self, body: str) -> None:
        result: subprocess.CompletedProcess[str] = subprocess.run(
            [sys.executable, "-c", BOOTSTRAP + textwrap.dedent(body)],
            cwd=Path(__file__).resolve().parents[1],
            capture_output=True,
            text=True,
            timeout=15,
        )
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)

    def test_shell_and_isolated_python_skills_observe_owner_time_after_restart(
        self,
    ) -> None:
        self.run_isolated('''
            async def main() -> None:
                # Winter and summer UTC timestamps just before midnight.
                probe: str = ("python3 -I -c 'from datetime import datetime; "
                              "print(datetime.fromtimestamp(1767308400), datetime.fromtimestamp(1782946800))'")
                try:
                    with patch.dict(os.environ, TZ="UTC", SENKO_TIMEZONE=""):
                        assert await TerminalTool.command('printf %s "$TZ"') == "Europe/Berlin"
                        assert await TerminalTool.command(probe) == "2026-01-02 00:00:00 2026-07-02 01:00:00"
                        assert os.environ["TZ"] == "UTC"
                        os.environ["SENKO_TIMEZONE"] = "UTC"
                        await TerminalTool.restart()
                        assert await TerminalTool.command(probe) == "2026-01-01 23:00:00 2026-07-01 23:00:00"
                finally:
                    await TerminalTool.close()
            asyncio.run(main())
        ''')

    def test_import_is_lazy_and_all_entrypoints_recreate_owned_session(
        self,
    ) -> None:
        self.run_isolated('''
            async def main() -> None:
                assert "terminal_command" in TerminalTool.tools
                assert "terminal_read" in TerminalTool.tools
                assert "terminal_write" in TerminalTool.tools
                await TerminalTool.read()
                first: Any = TerminalTool.process
                assert first is not None and first.isalive()
                assert await TerminalTool.command("export SENKO_TEST_VAR=retained") == ""
                assert await TerminalTool.command("printf '%s' \\\"$SENKO_TEST_VAR\\\"") == "retained"
                assert TerminalTool.process is first
                await TerminalTool.close()
                assert not first.isalive()
                assert TerminalTool.process is None
                assert TerminalTool.stream is None and TerminalTool.screen_buffer is None
                await TerminalTool.write("printf 'new session'\\n")
                second: Any = TerminalTool.process
                assert second is not None and second.pid != first.pid
                assert await TerminalTool.command("printf '%s' \\\"${SENKO_TEST_VAR-unset}\\\"") == "unset"
                await TerminalTool.close()
                assert not second.isalive()
            asyncio.run(main())
        ''')

    def test_restart_reaps_blocked_shell_and_timeout_recovers(self) -> None:
        self.run_isolated('''
            async def main() -> None:
                assert "terminal_restart" in TerminalTool.tools
                await TerminalTool.command("export OLD=1")
                first: Any = TerminalTool.process
                blocked: asyncio.Task[str] = asyncio.create_task(TerminalTool.command("read -r WAIT"))
                await asyncio.sleep(.05)
                await asyncio.wait_for(TerminalTool.restart(), 2)
                assert blocked.cancelled() and not first.isalive()
                assert await TerminalTool.command('echo "${OLD-unset}"') == "unset"
                second: Any = TerminalTool.process
                with patch.object(TerminalTool, "timeout", .1):
                    try:
                        await TerminalTool.command("read -r WAIT")
                    except TimeoutError as error:
                        assert "side effects" in str(error)
                    else:
                        raise AssertionError("stalled command did not time out")
                assert not second.isalive()
                assert await TerminalTool.command("echo ready") == "ready"
                await TerminalTool.close()
            asyncio.run(main())
        ''')

    def test_sleep_hook_and_shutdown_reap_shell_and_allow_recreation(
        self,
    ) -> None:
        self.run_isolated('''
            from types import SimpleNamespace
            from unittest.mock import AsyncMock
            from core.components.runtime import Runtime, close_terminal
            async def main() -> None:
                await TerminalTool.command("printf first")
                first: Any = TerminalTool.process
                from core.components.modes import supervise_modes
                from core.components.mode import ModeState
                from senko_protocol.enum import RuntimeMode
                ModeState.mode = RuntimeMode.SLEEP
                ModeState.changed = asyncio.Event()
                sleeping: Any = SimpleNamespace(
                    senko=SimpleNamespace(history=SimpleNamespace(load=AsyncMock()), update_content=AsyncMock()),
                    voice=SimpleNamespace(stop_talking=AsyncMock()), stt=None,
                )
                supervisor: asyncio.Task[None] = asyncio.create_task(supervise_modes(sleeping))
                while TerminalTool.process is not None or first.isalive():
                    await asyncio.sleep(.001)
                supervisor.cancel()
                await asyncio.gather(supervisor, return_exceptions=True)
                assert TerminalTool.process is None and not first.isalive()
                await TerminalTool.command("printf second")
                second: Any = TerminalTool.process
                runtime: Any = SimpleNamespace(
                    senko=SimpleNamespace(history=SimpleNamespace(close=AsyncMock()), client=SimpleNamespace(close=AsyncMock())),
                    voice=SimpleNamespace(close=AsyncMock()), ipc=SimpleNamespace(close=AsyncMock()),
                )
                await Runtime.close(runtime)
                assert TerminalTool.process is None and not second.isalive()
            asyncio.run(main())
        ''')

    def test_close_cancels_waiting_command_and_queued_command_does_not_run(
        self,
    ) -> None:
        self.run_isolated('''
            async def main() -> None:
                await TerminalTool.command("printf ready")
                process: Any = TerminalTool.process
                blocked: asyncio.Task[str] = asyncio.create_task(TerminalTool.command("read -r SENKO_WAIT"))
                await asyncio.sleep(.05)
                queued: asyncio.Task[str] = asyncio.create_task(TerminalTool.command("printf should-not-run"))
                await asyncio.sleep(0)
                await asyncio.wait_for(TerminalTool.close(), 2)
                results: list[Any] = await asyncio.gather(blocked, queued, return_exceptions=True)
                assert isinstance(results[0], asyncio.CancelledError), results
                assert isinstance(results[1], ValueError), results
                assert TerminalTool.process is None and not process.isalive()
            asyncio.run(main())
        ''')

    def test_repeated_close_during_spawn_joins_thread_before_return(
        self,
    ) -> None:
        self.run_isolated('''
            async def main() -> None:
                entered: threading.Event = threading.Event()
                release: threading.Event = threading.Event()
                spawn: Any = TerminalTool._spawn
                def gated() -> None:
                    entered.set()
                    assert release.wait(5)
                    spawn()
                with patch.object(TerminalTool, "_spawn", side_effect=gated):
                    command: asyncio.Task[str] = asyncio.create_task(TerminalTool.command("printf should-not-run"))
                    while not entered.is_set():
                        await asyncio.sleep(.001)
                    first: asyncio.Task[None] = asyncio.create_task(TerminalTool.close())
                    await asyncio.sleep(0)
                    second: asyncio.Task[None] = asyncio.create_task(TerminalTool.close())
                    await asyncio.sleep(0)
                    release.set()
                    await asyncio.wait_for(asyncio.gather(first, second), 3)
                    result: list[Any] = await asyncio.gather(command, return_exceptions=True)
                    assert isinstance(result[0], asyncio.CancelledError), result
                    assert TerminalTool.process is None
                    assert TerminalTool.stream is None and TerminalTool.screen_buffer is None
            asyncio.run(main())
        ''')

    def test_native_callback_cancellation_does_not_spin(self) -> None:
        self.run_isolated('''
            async def main() -> None:
                def cancelled() -> None:
                    raise asyncio.CancelledError
                try:
                    await asyncio.wait_for(TerminalTool._blocking(cancelled), 1)
                except asyncio.CancelledError:
                    pass
                else:
                    raise AssertionError("callback cancellation was swallowed")
                assert TerminalTool.process is None
            asyncio.run(main())
        ''')

    def test_multiline_output_and_prompt_text_cannot_shift_following_results(
        self,
    ) -> None:
        self.run_isolated(r'''
            async def main() -> None:
                try:
                    output: str = await TerminalTool.command("printf first\nprintf second\n# trailing comment")
                    assert output == "firstsecond", repr(output)
                    assert await TerminalTool.command("printf third") == "third"
                    literal: str = await TerminalTool.command("printf '__SENKO_PROMPT__ is text'")
                    assert literal == "__SENKO_PROMPT__ is text", repr(literal)
                    assert await TerminalTool.command("printf valid") == "valid"
                    here: str = await TerminalTool.command("cat <<'EOF'\nПривіт, 'Сенко'!\nEOF")
                    assert here == "Привіт, 'Сенко'!", repr(here)
                    await TerminalTool.command("false")
                    assert await TerminalTool.command('printf %s "$?"') == "1"
                finally:
                    await TerminalTool.close()
            asyncio.run(main())
        ''')

    def test_verbose_command_keeps_both_ends_and_drains_without_desynchronizing(
        self,
    ) -> None:
        self.run_isolated(r'''
            async def main() -> None:
                try:
                    output: str = await TerminalTool.command("printf 'first%080000dlast' 1")
                    assert output.startswith("first") and output.endswith("1last")
                    assert "characters omitted" in output and len(output) < TerminalTool.output_limit + 100
                    assert await TerminalTool.command("printf next") == "next"
                    with patch.object(TerminalTool, "timeout", .15):
                        try:
                            await TerminalTool.command("yes verbose")
                        except TimeoutError:
                            pass
                        else:
                            raise AssertionError("continuous output ignored timeout")
                    assert TerminalTool.process is None
                    assert await TerminalTool.command("printf fresh") == "fresh"
                finally:
                    await TerminalTool.close()
            asyncio.run(main())
        ''')
