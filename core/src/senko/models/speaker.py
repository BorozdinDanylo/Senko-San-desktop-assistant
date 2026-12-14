from core.components.openai_http import ipv4_client
from senko.phrases import boundary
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
    ResponseFunctionToolCallParam,
    ResponseUsage,
)
from uuid import uuid4
import asyncio
import emoji
from core import meter
from core.components.window import tokens
from time import monotonic
import logging
from openai import OpenAIError
from core.components.mode import ModeState
from core.components.incoming import IncomingMessage
from core.memory.service import MemoryService
from senko_protocol.enum import RuntimeMode
from core.telegram.citations import CitationRegistry, current_citations
from contextvars import Token


logger: logging.Logger = logging.getLogger(__name__)
MAX_RESPONSE_TOKENS: int = 8_192
MAX_TOOL_ROUNDS: int = 12
RESPONSE_TIMEOUT_SECONDS: float = 180.0


class Speaker:
    def __init__(self) -> None:
        self.history: History = History()
        self.context: str = ""
        self.memory: MemoryService = MemoryService()
        self.vision_outputs: dict[str, FunctionCallOutput] = {}
        self.citations: CitationRegistry = CitationRegistry()

        self.client: AsyncOpenAI = AsyncOpenAI(http_client=ipv4_client())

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
            text: str | IncomingMessage = await Queues.text_analiz.get()
            trace: meter.Trace = getattr(text, "trace", None) or meter.Trace("background")
            meter.activate(trace)
            meter.mark("queue", trace.queued)
            ModeState.input_generation += 1
            if trace.source == "background" and isinstance(text, str) and text.startswith("[Background Codex Task"):
                text = IncomingMessage(text=text, trace=trace)
            try:
                if isinstance(text, IncomingMessage) and not text.stored and text.is_current is not None and not text.is_current():
                    ModeState.background_pending = max(0, ModeState.background_pending - 1)
                    continue
                await self.accept_input(text)
                await self.respond()
            except asyncio.CancelledError:
                if isinstance(text, IncomingMessage):
                    # Resume the interrupted turn after a mode transition, using
                    # its already stored input instead of appending it twice.
                    Queues.text_analiz.put_nowait(text)
                    ModeState.background_pending += 1
                raise
            except (OpenAIError, ValueError, TimeoutError) as error:
                # Do not let a bad request restart Core and resubmit it forever.
                logger.error("Response stopped: %s", type(error).__name__)
                ModeState.requested = None
                ModeState.pending_voice = None
                await Events.on_voice_phase.emit("", "idle")
            finally:
                Queues.text_analiz.task_done()

    async def respond(self) -> None:
        """Let queued input revise the plan after the current tool has finished."""
        generation: int = NewMessage.generation
        round_index: int
        for round_index in range(MAX_TOOL_ROUNDS):
            trace: meter.Trace | None = meter.current.get()
            if trace:
                trace.round = round_index
            has_tools: bool = await self.generate_response(generation)
            if has_tools and not Queues.text_analiz.empty():
                # Persist tool results in the old chunk. The live loop will take
                # the next input into a new chunk before asking the model again.
                await self.history.open_new_chunk()
                ModeState.requested = None
                return
            if not has_tools:
                break
        else:
            raise ValueError("Tool round budget exhausted; wait for new user input")
        await self.history.open_new_chunk()
        if ModeState.requested is not None:
            requested: RuntimeMode = ModeState.requested
            ModeState.requested = None
            if not Queues.text_analiz.empty():
                # Process newer input before applying a decision from older context.
                return
            if requested == RuntimeMode.SLEEP and ModeState.background_pending:
                requested = RuntimeMode.SILENT
            await ModeState.request(requested)

    async def accept_input(self, text: str | IncomingMessage) -> None:
        ModeState.pending_voice = None
        started: float = monotonic()
        await self.memory.retrieve(text.text if isinstance(text, IncomingMessage) else text)
        meter.mark("memory", started)
        if isinstance(text, IncomingMessage):
            accepting: asyncio.Task[None] = asyncio.create_task(self.accept_incoming(text))
            try:
                await asyncio.shield(accepting)
            except asyncio.CancelledError:
                # Finish the history transaction before the supervisor starts
                # another worker or the Telegram inbox is closed.
                await accepting
                raise
            return
        await self.update_content("user", text)
        if not isinstance(text, meter.Input) and text.startswith("[Background Codex Task"):
            ModeState.background_pending = max(0, ModeState.background_pending - 1)

    async def accept_incoming(self, message: IncomingMessage) -> None:
        if not message.stored:
            await self.update_content("user", message.text)
            if message.acknowledge is not None:
                message.acknowledge()
            message.stored = True
        ModeState.background_pending = max(0, ModeState.background_pending - 1)

    async def generate_response(self, generation: int | None = None) -> bool:
        if generation is None:
            generation = NewMessage.generation
        started: float = monotonic()
        await self.history.prepare_request()
        ModeState.set_work("generating")
        source: list[ResponseInputItemParam]
        estimate: int
        if isinstance(self.history, History):
            source, estimate = self.history.request(Tool.tools_shamas, self.memory.context, len(self.vision_outputs))
        else:
            source = self.history.get()
            estimate = tokens(source) + tokens(Tool.tools_shamas) + 256
        messages: list[ResponseInputItemParam] = [
            self.vision_outputs.get(item["call_id"], item)
            if item.get("type") == "function_call_output" else item
            for item in source
        ]
        if self.memory.context:
            messages.append(EasyInputMessageParam(role="user", content=self.memory.context))
        meter.mark("history", started)
        trace: meter.Trace | None = meter.current.get()
        response_id: str = uuid4().hex
        if trace and not ModeState.silent:
            with meter.database() as db:
                db.execute("INSERT INTO playback VALUES(?,?,?)", (response_id, trace.event, trace.start))
        if not ModeState.silent:
            await Events.on_response_started.emit(response_id)

        tool_calls: list[ResponseFunctionToolCall] = []
        persisted_calls: list[ResponseFunctionToolCallParam] = []
        answered: set[str] = set()
        output_items: list[ResponseInputItemParam] = []
        pending_text: str = ""
        buffer: str = ""
        speech_started: bool = False
        # Some offline consumers construct Speaker without __init__. Keep this
        # state local to the dialogue, including across tool continuation rounds.
        if not hasattr(self, "citations"):
            self.citations = CitationRegistry()
        citation_token: Token[CitationRegistry | None] = current_citations.set(self.citations)
        try:
            async with asyncio.timeout(RESPONSE_TIMEOUT_SECONDS):
                meter.begin("dialogue", SENKO_MODEL_NAME, inputs=estimate,
                            outputs=MAX_RESPONSE_TOKENS, searches=1)
                first: bool = True
                sent: float = monotonic()
                stream: AsyncStream[ResponseStreamEvent] = await self.client.responses.create(
                    model=SENKO_MODEL_NAME,
                    input=messages,
                    tools=[*Tool.tools_shamas, {"type": "web_search"}],
                    tool_choice="auto",
                    reasoning=SENKO_REASONING_MODE,
                    max_output_tokens=MAX_RESPONSE_TOKENS,
                    stream=True,
                )
                try:
                    event: ResponseStreamEvent
                    async for event in stream:
                        match event.type:
                            case "response.web_search_call.in_progress" | "response.web_search_call.searching":
                                ModeState.set_work("tool:web_search")
                            case "response.web_search_call.completed":
                                ModeState.set_work("generating")
                            case "response.output_text.delta":
                                if first:
                                    meter.mark("first_token", sent)
                                    first = False
                                delta_event: ResponseTextDeltaEvent = cast(ResponseTextDeltaEvent, event)
                                # Persist model text independently of asynchronous speech tracking.
                                pending_text += delta_event.delta
                                buffer += emoji.replace_emoji(delta_event.delta)
                                stop: int | None
                                while (stop := boundary(buffer)) is not None:
                                    if generation == NewMessage.generation and not speech_started and not ModeState.silent:
                                        await Events.on_voice_phase.emit(response_id, "synthesizing")
                                        speech_started = True
                                    await self.speech_chunk(response_id, buffer[:stop], generation)
                                    buffer = buffer[stop:]

                            case "response.output_item.done":
                                done_event: ResponseOutputItemDoneEvent = cast(ResponseOutputItemDoneEvent, event)
                                self.citations.remember_item(done_event.item)
                                if pending_text:
                                    output_items.append(EasyInputMessageParam(role="assistant", content=pending_text))
                                    pending_text = ""
                                if done_event.item.type == "function_call":
                                    tool_call: ResponseFunctionToolCall = cast(ResponseFunctionToolCall, done_event.item)
                                    tool_calls.append(tool_call)
                                    output_items.append(ResponseFunctionToolCallParam(
                                        type="function_call", call_id=tool_call.call_id,
                                        name=tool_call.name, arguments=tool_call.arguments,
                                    ))
                            case "response.completed" | "response.incomplete":
                                meter.finish(event.response)
                                completed_item: object
                                for completed_item in getattr(event.response, "output", []):
                                    self.citations.remember_item(completed_item)
                                usage: ResponseUsage | None = event.response.usage
                                if usage is not None and isinstance(self.history, History):
                                    self.history.window.usage(usage)
                                if usage is not None:
                                    logger.info(
                                        "OpenAI response=%s status=%s input_tokens=%s output_tokens=%s "
                                        "cached_tokens=%s reasoning_tokens=%s",
                                        event.response.id, event.response.status,
                                        usage.input_tokens, usage.output_tokens,
                                        getattr(getattr(usage, "input_tokens_details", None), "cached_tokens", None),
                                        getattr(getattr(usage, "output_tokens_details", None), "reasoning_tokens", None),
                                    )
                                if event.type == "response.incomplete":
                                    raise ValueError("Response incomplete; automatic continuation disabled")
                            case "response.failed" | "error":
                                raise ValueError("OpenAI stream reported failure")
                finally:
                    closer: Callable[[], Awaitable[None]] = getattr(stream, "close", None) or getattr(stream, "aclose")
                    await closer()

            if buffer.strip():
                if generation == NewMessage.generation and not speech_started and not ModeState.silent:
                    await Events.on_voice_phase.emit(response_id, "synthesizing")
                await self.speech_chunk(response_id, buffer, generation)
            elif generation == NewMessage.generation and not speech_started and not ModeState.silent:
                await Events.on_voice_phase.emit(response_id, "idle")
            if pending_text:
                output_items.append(EasyInputMessageParam(role="assistant", content=pending_text))

            self.vision_outputs.clear()

            item: ResponseInputItemParam
            for item in output_items:
                await self.history.add(item)
                if item.get("type") == "function_call":
                    persisted_calls.append(cast(ResponseFunctionToolCallParam, item))

            # Save each result immediately so cancellation of a later tool cannot
            # erase a successful earlier result or leave its call unanswered.
            call: ResponseFunctionToolCall
            for call in tool_calls:
                if not Queues.text_analiz.empty():
                    # Complete every recorded call/output pair without running
                    # further actions based on context the user has just revised.
                    result: FunctionCallOutput = FunctionCallOutput(
                        type="function_call_output", call_id=call.call_id,
                        output="Not executed: new input arrived. Reassess this action with the new message before calling it again.",
                    )
                else:
                    ModeState.set_work(f"tool:{call.name}")
                    result = await Tool.execute(call)
                if isinstance(result["output"], list):
                    # Keep image bytes only until the next model response. SQLite
                    # receives a text marker, never the screenshot payload.
                    self.vision_outputs[result["call_id"]] = result
                    await self.history.add(FunctionCallOutput(
                        type="function_call_output", call_id=result["call_id"],
                        output="Screenshot captured and supplied for visual analysis; image is not retained.",
                    ))
                else:
                    await self.history.add(result)
                answered.add(result["call_id"])
            return bool(tool_calls)
        except asyncio.CancelledError:
            pending: ResponseFunctionToolCallParam
            for pending in persisted_calls:
                if pending["call_id"] not in answered:
                    await self.history.add(FunctionCallOutput(
                        type="function_call_output", call_id=pending["call_id"],
                        output="Runtime mode changed; tool turn interrupted. Inspect actual state before resuming.",
                    ))
            raise
        finally:
            current_citations.reset(citation_token)
            ModeState.set_work("idle")
            NewMessage.clear()

    @staticmethod
    async def speech_chunk(response_id: str, text: str, generation: int) -> None:
        if generation != NewMessage.generation:
            return
        NewMessage.add_text(text)
        meter.mark("first_fragment")
        if not ModeState.silent:
            meter.mark("first_phrase")
        if not ModeState.silent:
            await Queues.tts_queue.put((response_id, text))
