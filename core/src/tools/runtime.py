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
        mode: Annotated[RuntimeMode, Field(description="Desired mode: active, silent, or sleep")],
    ) -> str:
        """Change your work mode. Sleep is standby: incoming Telegram or Codex results wake you in silent mode."""
        requested: RuntimeMode = RuntimeMode(mode)
        ModeState.requested = requested
        return f"Runtime mode transition to {requested.value} requested; queued until this reply, speech synthesis, and playback finish."

    @staticmethod
    @Tool.tool
    async def set_work_goal(
        goal: Annotated[str, Field(description="Short concrete current objective for the tray tooltip; empty to clear")],
    ) -> str:
        """Set your current work objective before silent work and whenever your objective changes."""
        ModeState.set_work(goal=goal.strip()[:500])
        return "Work goal updated."

    @staticmethod
    @Tool.tool
    async def get_mode() -> str:
        """Inspect your current runtime mode."""
        return ModeState.mode.value
