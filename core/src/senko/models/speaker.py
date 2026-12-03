from senko import SENKO_PROMPT, SENKO_MODEL_NAME, SENKO_REASONING_MODE, NewMessage
from core.components import Queues, Events, History
from tools import Tool
from typing import Literal, cast
from collections.abc import Awaitable, Callable
from openai import AsyncOpenAI, AsyncStream
from openai.types.responses.response_input_param import FunctionCallOutput
from openai.types.responses import (
    ResponseInputItemParam,
    EasyInputMessageParam,
    ResponseStreamEvent,
    ResponseOutputItemDoneEvent,
    ResponseTextDeltaEvent,
    ResponseFunctionToolCall,
    ResponseReasoningItemParam,
    ResponseReasoningItem,
    ResponseFunctionToolCallParam
)
from uuid import uuid4
import asyncio
import emoji
from core.components.mode import ModeState
from senko_protocol.enum import RuntimeMode


class Speaker:
    def __init__(self) -> None:
        self.history: History = History()
        self.context: str = ""

        self.client: AsyncOpenAI = AsyncOpenAI()

    async def update_content(
            self,
            role: Literal["user", "assistant"],
            content: str,
    ) -> None:

        if content == "":
            return

        new_content: EasyInputMessageParam = {
            "role": role,
            "content": content,
        }

        await self.history.add(new_content)

    @property
    def prompt(self) -> ResponseInputItemParam:
        prompt: ResponseInputItemParam = {
            "role": "system",
            "content": SENKO_PROMPT,
        }

        return prompt

    async def live(self) -> None:
        print("Senko-San is ready")
        while True:
            text: str = await Queues.text_analiz.get()
            if text.startswith("[Background Codex Task"):
                ModeState.background_pending = max(0, ModeState.background_pending - 1)
            tool_calls: list[ResponseFunctionToolCall] = []
            answered: set[str] = set()
            try:
                # await Events.on_interrupt.emit()
                await asyncio.sleep(0)  # Drain queued speech before the next response.
                await self.update_content("user", text)
                messages: list[ResponseInputItemParam] = self.history.get()

                response_id: str = uuid4().hex
                if not ModeState.silent:
                    await Events.on_response_started.emit(response_id)

                stream: AsyncStream[ResponseStreamEvent] = await self.client.responses.create(
                    model=SENKO_MODEL_NAME,
                    input=messages,
                    tools=Tool.tools_shamas,
                    tool_choice="auto",
                    reasoning=SENKO_REASONING_MODE,
                    stream=True,
                )

                buffer: str = ""
                try:
                    async for event in stream:
                        match event.type:
                            case "response.output_text.delta":
                                delta_event: ResponseTextDeltaEvent = cast(ResponseTextDeltaEvent, event)

                                text = emoji.replace_emoji(delta_event.delta)
                                buffer += text

                                if any(char in buffer for char in ".!?…"):
                                    print(f"{buffer=}")
                                    NewMessage.add_text(buffer)
                                    if not ModeState.silent:
                                        await Queues.tts_queue.put((response_id, buffer))
                                    buffer = ""

                            case "response.output_item.done":
                                done_event: ResponseOutputItemDoneEvent = cast(ResponseOutputItemDoneEvent, event)
                                if done_event.item.type == "function_call":
                                    tool_call: ResponseFunctionToolCall = cast(ResponseFunctionToolCall, done_event.item)
                                    tool_calls.append(tool_call)
                                    await self.history.add(ResponseFunctionToolCallParam(
                                        type="function_call",
                                        call_id=tool_call.call_id,
                                        name=tool_call.name,
                                        arguments=tool_call.arguments,
                                    ))

                                elif done_event.item.type == "reasoning":
                                    reasoning: ResponseReasoningItem = cast(ResponseReasoningItem, done_event.item)

                                    reasoning_param: ResponseReasoningItemParam = cast(
                                        ResponseReasoningItemParam,
                                        reasoning.model_dump(exclude_none=True),
                                    )

                                    await self.history.add(reasoning_param)

                            case "response.completed":
                                print()
                finally:
                    closer: Callable[[], Awaitable[None]] = getattr(stream, "close", None) or getattr(stream, "aclose")
                    await closer()

                if buffer:
                    print(buffer)
                    NewMessage.add_text(buffer)
                    if not ModeState.silent:
                        await Queues.tts_queue.put((response_id, buffer))

                if tool_calls:
                    tool_answers: list[FunctionCallOutput] = await self.start_tools(tool_calls)

                    if len(tool_calls) != len(tool_answers):
                        raise RuntimeError(
                            f"Tool calls: {len(tool_calls)}, "
                            f"Tool answers: {len(tool_answers)}"
                        )

                    for tool_answer in tool_answers:
                        await self.history.add(tool_answer)
                        answered.add(tool_answer["call_id"])

                    print("Recalling Senko...")
                    await Queues.text_analiz.put("")

                answer: str = NewMessage.full_text.strip() if ModeState.silent else NewMessage.get_message()
                await self.update_content("assistant", answer)
                NewMessage.clear()
                await self.history.open_new_chunk()
                if ModeState.requested is not None:
                    requested: RuntimeMode = ModeState.requested
                    ModeState.requested = None
                    if requested == RuntimeMode.SLEEP and ModeState.background_pending:
                        requested = RuntimeMode.SILENT
                    if requested != ModeState.mode:
                        previous: RuntimeMode = ModeState.mode
                        await ModeState.request(requested)
                        if ModeState.mode != previous:
                            await asyncio.Event().wait()  # Supervisor cancels this worker before the next turn.

                # Give the transcription router current context without resetting playback tracking.
                # answer = NewMessage.get_message(clear=False)
                # await Events.on_senko_answer.emit(answer)
            except asyncio.CancelledError:
                for pending in tool_calls:
                    if pending.call_id not in answered:
                        await self.history.add(FunctionCallOutput(
                            type="function_call_output", call_id=pending.call_id,
                            output="Runtime mode changed; tool turn interrupted. Inspect actual state before resuming.",
                        ))
                NewMessage.clear()
                raise
            finally:
                Queues.text_analiz.task_done()


    @staticmethod
    async def start_tools(tool_calls: list[ResponseFunctionToolCall]) -> list[FunctionCallOutput]:
        results: list[FunctionCallOutput] = []
        if not tool_calls:
            return []

        for call in tool_calls:
            results.append(await Tool.execute(call))

        print(results)
        return results




