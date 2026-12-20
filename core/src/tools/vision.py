# Інструмент передає запит на отримання зображення для аналізу.

"""Desktop vision tools available to Senko."""

import base64

from openai.types.responses.response_function_call_output_item_list_param import (
    ResponseFunctionCallOutputItemListParam,
)

from tools.types.tool import Tool


class VisionTool(Tool):
    @staticmethod
    @Tool.tool
    async def screenshot() -> ResponseFunctionCallOutputItemListParam:
        """Capture the user's current desktop to inspect and analyze what is on screen."""
        from core.components.runtime import Runtime

        data: bytes = await Runtime().ipc.capture_screen()
        encoded: str = base64.b64encode(data).decode("ascii")
        return [
            {
                "type": "input_image",
                "image_url": f"data:image/png;base64,{encoded}",
                "detail": "high",
            }
        ]
