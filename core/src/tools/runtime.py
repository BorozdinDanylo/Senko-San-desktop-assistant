# Запит на зміну режиму чекає завершення відповіді та її відтворення.

"""Assistant-controlled transitions queued after the full reply and playback."""

from typing import Annotated
from pydantic import Field
from core.components.mode import ModeState
from senko_protocol.enum import RuntimeMode
from tools.types.tool import Tool


class RuntimeTool(Tool):
    @staticmethod
    @Tool.tool
    async def set_mode(
        mode: Annotated[
            RuntimeMode,
            Field(description="Desired mode: active, silent, or sleep"),
        ],
    ) -> str:
        """Change your work mode. Sleep is standby: incoming Telegram or Codex results wake you in silent mode."""
        requested: RuntimeMode = RuntimeMode(mode)
        ModeState.requested = requested
        if requested != RuntimeMode.ACTIVE:
            ModeState.pending_voice = None
        return f"Runtime mode transition to {requested.value} requested; queued until this reply, speech synthesis, and playback finish."

    @staticmethod
    @Tool.tool
    async def queue_voice(
        text: Annotated[
            str,
            Field(
                description="One concise spoken notice authorized by the owner's explicit at-computer voice preference"
            ),
        ],
    ) -> str:
        """Stage speech from Silent and request Active; deliver after audio workers start.

        Use only when the owner explicitly authorized voice while at the computer.
        This confirms scheduling, not playback. Do not duplicate the notice in an
        ordinary assistant reply. New incoming input cancels the staged notice.
        """
        if ModeState.mode == RuntimeMode.ACTIVE:
            raise ValueError("Already Active; use ordinary spoken response")
        if not text.strip() or len(text) > 2000:
            raise ValueError("Voice notice must contain 1–2000 characters")
        ModeState.pending_voice = text.strip()
        ModeState.requested = RuntimeMode.ACTIVE
        return "Voice notice staged; Active transition requested. Playback is not yet confirmed."

    @staticmethod
    @Tool.tool
    async def set_work_goal(
        goal: Annotated[
            str,
            Field(
                description="Short concrete current objective for the tray tooltip; empty to clear"
            ),
        ],
    ) -> str:
        """Set your current work objective before silent work and whenever your objective changes."""
        ModeState.set_work(goal=goal.strip()[:500])
        return "Work goal updated."

    @staticmethod
    @Tool.tool
    async def get_mode() -> str:
        """Inspect your current runtime mode."""
        return ModeState.mode.value
