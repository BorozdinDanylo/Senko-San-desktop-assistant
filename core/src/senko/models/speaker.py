# Цикл діалогу узгоджує генерацію відповіді, виклики інструментів,
# історію й озвучення.

from core.components.openai_http import ipv4_client
from senko.phrases import LOCAL_FIRST_CLAUSE, boundary
from senko import (
    SENKO_PROMPT,
    SENKO_MODEL_NAME,
    SENKO_REASONING_MODE,
    NewMessage,
)
from core.components import Queues, Events, History
from tools import Tool
from typing import Any, Literal, cast, TYPE_CHECKING
from core.routing import CLOCK, InvalidRoute, OFF, Qwen, Route, Source, enabled
from collections.abc import Awaitable, Callable, Coroutine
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
from contextlib import nullcontext
from contextvars import Token


if TYPE_CHECKING:
    from tools.local import Policy


logger: logging.Logger = logging.getLogger(__name__)
MAX_RESPONSE_TOKENS: int = 8_192
MAX_TOOL_ROUNDS: int = 12
RESPONSE_TIMEOUT_SECONDS: float = 180.0


async def settle(write: Coroutine[Any, Any, None]) -> None:
    """Finish a short history write and its bookkeeping before propagating cancellation."""
    task: asyncio.Task[None] = asyncio.create_task(write)
    cancelled: bool = False

    while not task.done():
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError:
            cancelled = True

    task.result()
    if cancelled:
        raise asyncio.CancelledError


def api_schemas(schemas: list[Any], hybrid: bool) -> list[Any]:
    """Expose only configured transports, keeping the global registry intact."""
    from core.telegram.service import TelegramService

    service: TelegramService | None = TelegramService.current
    bot: bool = bool(service and getattr(service.config, "bot_enabled", False))
    account: bool = bool(
        not hybrid and service and service.config.account_enabled
    )
    return [
        schema
        for schema in schemas
        if (bot or not schema["name"].startswith("telegrambot_"))
        and (account or not schema["name"].startswith("telegramaccount_"))
    ]


class Speaker:
    qwen: Qwen | None = None
    policy: Policy | None = None
    route: Route | None = None
    source: Source = Source.EVENT

    async def select(
        self, text: str | IncomingMessage, trace: meter.Trace
    ) -> None:
        self.policy = None
        self.route = None
        if not self.qwen:
            return
        self.source = (
            Source(trace.source) if trace.source in Source else Source.EVENT
        )
        if isinstance(text, IncomingMessage) and text.media:
            self.source = Source.MEDIA
        if self.source not in {Source.VOICE, Source.BOT, Source.TEXT}:
            self.route = Route.LOW
            return
        raw: str = (
            (text.owner_text if text.owner_text is not None else text.text)
            if isinstance(text, IncomingMessage)
            else text
        )
        self.route = (
            text.route if isinstance(text, IncomingMessage) else None
        ) or await self.qwen.classify(raw)
        if isinstance(text, IncomingMessage):
            text.route = self.route

        if self.route == Route.LOCAL:
            from tools.local import Policy

            if isinstance(text, IncomingMessage):
                text.policy = text.policy or Policy(
                    self.source, raw, self.memory
                )
                self.policy = text.policy
            else:
                self.policy = Policy(self.source, raw, self.memory)

    async def notice(self, content: str) -> None:
        if ModeState.silent:
            from core.telegram.service import TelegramService

            if TelegramService.current and self.source == Source.BOT:
                await TelegramService.current.bot.send(content, None)
        else:
            response_id: str = await self.start_response()
            await self.speech_chunk(
                response_id, content, NewMessage.generation
            )
            NewMessage.clear()

    @staticmethod
    async def start_response() -> str:
        trace: meter.Trace | None = meter.current.get()
        response_id: str = meter.ResponseId(trace)
        if not ModeState.silent:
            if trace:
                with meter.database() as db:
                    db.execute(
                        "INSERT INTO playback VALUES(?,?,?)",
                        (response_id, trace.event, trace.start),
                    )
            await Events.on_response_started.emit(response_id)
        return response_id

    async def finish_chunk(self) -> None:
        if self.policy:
            await self.history.open_new_chunk(local=True)
        else:
            await self.history.open_new_chunk()

    def __init__(self) -> None:
        self.qwen = Qwen() if enabled() else None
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

        await settle(self.history.add(new_content))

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
            trace: meter.Trace = getattr(text, "trace", None) or meter.Trace(
                "background"
            )
            meter.activate(trace)
            meter.mark("queue", trace.queued)
            ModeState.input_generation += 1
            if (
                trace.source == "background"
                and isinstance(text, str)
                and text.startswith("[Background Codex Task")
            ):
                text = IncomingMessage(text=text, trace=trace)

            try:
                if (
                    isinstance(text, IncomingMessage)
                    and not text.stored
                    and text.is_current is not None
                    and not text.is_current()
                ):
                    ModeState.background_pending = max(
                        0, ModeState.background_pending - 1
                    )
                    continue
                owner: bool = trace.source in {"voice", "text", "bot"}

                with (
                    self.qwen.foreground()
                    if self.qwen and owner
                    else nullcontext()
                ):
                    self.vision_outputs = {}
                    await self.prepare_turn(text, trace)
                    await self.respond()
            except asyncio.CancelledError:
                if isinstance(text, IncomingMessage):
                    # Після зміни режиму продовжуємо перерваний діалог
                    # зі збереженого запиту, щоб не записувати його
                    # двічі.
                    Queues.text_analiz.put_nowait(text)
                    ModeState.background_pending += 1
                raise
            except (
                OpenAIError,
                ValueError,
                TimeoutError,
                RuntimeError,
            ) as error:
                # Один некоректний запит не повинен спричиняти
                # нескінченні перезапуски Core з повторною обробкою.
                logger.error("Response stopped: %s", type(error).__name__)
                ModeState.requested = None
                ModeState.pending_voice = None

                await self.history.open_new_chunk(local=True)
                if self.qwen and self.route in (None, Route.LOCAL):
                    try:
                        await self.notice(
                            "Уточни, будь ласка, що потрібно зробити."
                            if isinstance(error, InvalidRoute)
                            else "Не змогла завершити локальний запит. Перевір доступність моделі або скороти запит."
                        )
                    except RuntimeError:
                        logger.warning("Cannot deliver local failure notice")
                await Events.on_voice_phase.emit("", "idle")
            finally:
                Queues.text_analiz.task_done()

    async def prepare_turn(
        self, text: str | IncomingMessage, trace: meter.Trace
    ) -> None:
        if not self.qwen:
            await self.accept_input(text)
            return
        # Для класифікації достатньо початкової репліки. Навіть у разі
        # помилки маршрутизації завершуємо транзакцію історії та не
        # переносимо завдання на наступну репліку.
        selection: asyncio.Task[None] = asyncio.create_task(
            self.select(text, trace)
        )

        try:
            await self.accept_input(text)
            await selection
        finally:
            if not selection.done():
                selection.cancel()
            await asyncio.gather(selection, return_exceptions=True)

    async def respond(self) -> None:
        """Let queued input revise the plan after the current tool has finished."""
        generation: int = NewMessage.generation
        round_index: int

        for round_index in range(MAX_TOOL_ROUNDS):
            if self.policy:
                answer: str = await self.policy.direct_answer(
                    spoken=not ModeState.silent
                )
                if answer:
                    await self.update_content("assistant", answer)
                    if (
                        generation == NewMessage.generation
                        and Queues.text_analiz.empty()
                    ):
                        await self.notice(answer)
                    break
            trace: meter.Trace | None = meter.current.get()
            if trace:
                trace.round = round_index
            has_tools: bool = await self.generate_response(generation)

            if has_tools and not Queues.text_analiz.empty():
                # Результати інструментів належать до попереднього
                # блоку. Перед наступним зверненням до моделі цикл
                # відкриє новий блок для свіжого запиту.
                await self.finish_chunk()
                ModeState.requested = None
                return
            if not has_tools:
                break
        else:
            raise ValueError(
                "Tool round budget exhausted; wait for new user input"
            )

        await self.finish_chunk()
        if self.policy and self.policy.silent and not ModeState.silent:
            ModeState.requested = RuntimeMode.SILENT

        if ModeState.requested is not None:
            requested: RuntimeMode = ModeState.requested
            ModeState.requested = None
            if not Queues.text_analiz.empty():
                # Спочатку враховуємо нові дані, бо рішення за
                # попереднім контекстом могло застаріти.
                return
            if requested == RuntimeMode.SLEEP and ModeState.background_pending:
                requested = RuntimeMode.SILENT
            await ModeState.request(requested)

    async def accept_input(self, text: str | IncomingMessage) -> None:
        ModeState.pending_voice = None
        started: float = monotonic()
        try:
            if (
                self.qwen
                and isinstance(text, meter.Input)
                and text.trace.source == "voice"
                and CLOCK.fullmatch(text.strip())
            ):
                self.memory.context = ""
            else:
                await self.memory.retrieve(
                    text.text if isinstance(text, IncomingMessage) else text
                )
            meter.mark("memory", started)

            if isinstance(text, IncomingMessage):
                # Навіть повторне скасування не має розділити запис у
                # базу й підтвердження доставки або спотворити лічильник
                # при поверненні запиту в чергу.
                await settle(self.accept_incoming(text))
                return
        finally:
            if isinstance(text, IncomingMessage):
                ModeState.background_pending = max(
                    0, ModeState.background_pending - 1
                )

        await self.update_content("user", text)
        if not isinstance(text, meter.Input) and text.startswith(
            "[Background Codex Task"
        ):
            ModeState.background_pending = max(
                0, ModeState.background_pending - 1
            )

    async def accept_incoming(self, message: IncomingMessage) -> None:
        if not message.stored:
            await self.update_content("user", message.text)
            if message.acknowledge is not None:
                message.acknowledge()
            message.stored = True

    async def generate_response(self, generation: int | None = None) -> bool:
        if generation is None:
            generation = NewMessage.generation
        started: float = monotonic()
        local: Qwen | None = self.qwen if self.policy else None
        schemas: list[Any] = Tool.tools_shamas
        if not local:
            schemas = api_schemas(schemas, bool(self.qwen))
            await self.history.prepare_request()
        ModeState.set_work("generating")
        source: list[ResponseInputItemParam]
        estimate: int
        mandatory: str = (
            self.policy.required
            if self.policy and not self.policy.seen
            else ""
        )

        # Якщо політика вимагає конкретної дії, тимчасово показуємо
        # локальній моделі лише відповідний інструмент.
        if local and self.policy:
            schemas = [
                s
                for s in self.policy.schemas
                if not mandatory or s["name"] == mandatory
            ]
            source = self.history.local_request(
                schemas, self.memory.context, local.context
            )
            estimate = 0
        elif isinstance(self.history, History):
            source, estimate = self.history.request(
                schemas, self.memory.context, len(self.vision_outputs)
            )
        else:
            source = self.history.get()
            estimate = tokens(source) + tokens(schemas) + 256

        # Підставляємо зображення за ідентифікатором виклику лише під
        # час побудови запиту до віддаленої моделі.
        messages: list[ResponseInputItemParam] = [
            self.vision_outputs.get(item["call_id"], item)
            if not local and item.get("type") == "function_call_output"
            else item
            for item in source
        ]
        if self.memory.context and not local:
            messages.append(
                EasyInputMessageParam(role="user", content=self.memory.context)
            )
        meter.mark("history", started)
        response_id: str = await self.start_response()

        # Відстежуємо незавершені виклики, щоб навіть після переривання
        # кожен отримав запис про результат.
        tool_calls: list[ResponseFunctionToolCall] = []
        pending: dict[str, str] = {}

        async def record(entry: ResponseInputItemParam) -> None:
            await self.history.add(entry)
            if entry.get("type") == "function_call":
                pending[entry["call_id"]] = (
                    "Not executed: tool batch interrupted before dispatch."
                )
            elif entry.get("type") == "function_call_output":
                pending.pop(entry["call_id"])

        async def resolve_pending() -> None:
            identifier: str
            reason: str
            for identifier, reason in pending.items():
                await self.history.add(
                    FunctionCallOutput(
                        type="function_call_output",
                        call_id=identifier,
                        output=reason,
                    )
                )

        # Накопичуємо текст окремо від завершених елементів відповіді,
        # щоб почати озвучення до кінця генерації.
        output_items: list[ResponseInputItemParam] = []
        pending_text: str = ""
        buffer: str = ""
        speech_started: bool = False
        first_clause: int = LOCAL_FIRST_CLAUSE if local else 40
        # Деякі автономні викликачі створюють Speaker без __init__.
        # Зберігаємо стан у межах діалогу, включно з повторними
        # зверненнями після викликів інструментів.
        if not hasattr(self, "citations"):
            self.citations = CitationRegistry()
        citation_token: Token[CitationRegistry | None] = current_citations.set(
            self.citations
        )

        try:
            async with asyncio.timeout(
                local.timeout if local else RESPONSE_TIMEOUT_SECONDS
            ):
                params: dict[str, Any]
                client: AsyncOpenAI
                if local and self.policy:
                    client = local.client
                    params = dict(
                        model=local.model,
                        tools=schemas,
                        extra_body=OFF,
                        temperature=0,
                        max_output_tokens=512,
                    )
                    if mandatory:
                        params["tool_choice"] = "required"
                        messages[0]["content"] += self.policy.instruction()
                else:
                    client = self.client
                    meter.begin(
                        "dialogue",
                        SENKO_MODEL_NAME,
                        inputs=estimate,
                        outputs=MAX_RESPONSE_TOKENS,
                        searches=1,
                    )
                    params = dict(
                        model=SENKO_MODEL_NAME,
                        tools=[*schemas, {"type": "web_search"}],
                        tool_choice="auto",
                        max_output_tokens=MAX_RESPONSE_TOKENS,
                        reasoning={"effort": self.route.value[4:].lower()}
                        if self.route
                        else SENKO_REASONING_MODE,
                    )
                first: bool = True
                completed: bool = False
                sent: float = monotonic()
                stream: AsyncStream[
                    ResponseStreamEvent
                ] = await client.responses.create(
                    input=messages, stream=True, **params
                )

                try:
                    event: ResponseStreamEvent
                    async for event in stream:
                        match event.type:
                            case (
                                "response.web_search_call.in_progress"
                                | "response.web_search_call.searching"
                            ):
                                ModeState.set_work("tool:web_search")
                            case "response.web_search_call.completed":
                                ModeState.set_work("generating")
                            case "response.output_text.delta":
                                if mandatory:
                                    continue
                                if first:
                                    meter.mark("first_token", sent)
                                    first = False
                                delta_event: ResponseTextDeltaEvent = cast(
                                    ResponseTextDeltaEvent, event
                                )
                                # Зберігаємо текст моделі незалежно від
                                # того, яку частину вже озвучено.
                                pending_text += delta_event.delta
                                buffer += emoji.replace_emoji(
                                    delta_event.delta
                                )
                                stop: int | None

                                while (
                                    stop := boundary(
                                        buffer,
                                        first_clause
                                        if not speech_started
                                        else 80,
                                    )
                                ) is not None:
                                    if (
                                        generation == NewMessage.generation
                                        and not speech_started
                                        and not ModeState.silent
                                    ):
                                        await Events.on_voice_phase.emit(
                                            response_id, "synthesizing"
                                        )
                                        speech_started = True
                                    await self.speech_chunk(
                                        response_id, buffer[:stop], generation
                                    )
                                    buffer = buffer[stop:]

                            case "response.output_item.done":
                                done_event: ResponseOutputItemDoneEvent = cast(
                                    ResponseOutputItemDoneEvent, event
                                )
                                self.citations.remember_item(done_event.item)
                                if pending_text:
                                    output_items.append(
                                        EasyInputMessageParam(
                                            role="assistant",
                                            content=pending_text,
                                        )
                                    )
                                    pending_text = ""

                                if done_event.item.type == "function_call":
                                    tool_call: ResponseFunctionToolCall = cast(
                                        ResponseFunctionToolCall,
                                        done_event.item,
                                    )
                                    tool_calls.append(tool_call)
                                    output_items.append(
                                        ResponseFunctionToolCallParam(
                                            type="function_call",
                                            call_id=tool_call.call_id,
                                            name=tool_call.name,
                                            arguments=tool_call.arguments,
                                        )
                                    )
                            case "response.completed" | "response.incomplete":
                                completed = True
                                if local:
                                    meter.local("dialogue", event.response)
                                else:
                                    meter.finish(event.response)
                                completed_item: object

                                for completed_item in getattr(
                                    event.response, "output", []
                                ):
                                    self.citations.remember_item(
                                        completed_item
                                    )
                                usage: ResponseUsage | None = (
                                    event.response.usage
                                )
                                if (
                                    not local
                                    and usage is not None
                                    and isinstance(self.history, History)
                                ):
                                    self.history.window.usage(usage)

                                if usage is not None:
                                    logger.info(
                                        "OpenAI response=%s status=%s input_tokens=%s output_tokens=%s "
                                        "cached_tokens=%s reasoning_tokens=%s",
                                        event.response.id,
                                        event.response.status,
                                        usage.input_tokens,
                                        usage.output_tokens,
                                        getattr(
                                            getattr(
                                                usage,
                                                "input_tokens_details",
                                                None,
                                            ),
                                            "cached_tokens",
                                            None,
                                        ),
                                        getattr(
                                            getattr(
                                                usage,
                                                "output_tokens_details",
                                                None,
                                            ),
                                            "reasoning_tokens",
                                            None,
                                        ),
                                    )
                                if event.type == "response.incomplete":
                                    raise ValueError(
                                        "Response incomplete; automatic continuation disabled"
                                    )
                            case "response.failed" | "error":
                                raise ValueError(
                                    "OpenAI stream reported failure"
                                )
                finally:
                    closer: Callable[[], Awaitable[None]] = getattr(
                        stream, "close", None
                    ) or getattr(stream, "aclose")
                    await closer()

            if mandatory and (
                len(tool_calls) != 1 or tool_calls[0].name != mandatory
            ):
                raise ValueError("Missing mandatory tool")
            if (local or tool_calls) and not completed:
                raise ValueError("Interrupted response before completion")
            if any(not c.call_id for c in tool_calls) or len(
                {c.call_id for c in tool_calls}
            ) != len(tool_calls):
                raise ValueError("Missing or duplicate tool call ID")

            if buffer.strip():
                if (
                    generation == NewMessage.generation
                    and not speech_started
                    and not ModeState.silent
                ):
                    await Events.on_voice_phase.emit(
                        response_id, "synthesizing"
                    )
                await self.speech_chunk(response_id, buffer, generation)
            elif (
                generation == NewMessage.generation
                and not speech_started
                and not ModeState.silent
            ):
                await Events.on_voice_phase.emit(response_id, "idle")
            if pending_text:
                output_items.append(
                    EasyInputMessageParam(
                        role="assistant", content=pending_text
                    )
                )

            self.vision_outputs.clear()

            item: ResponseInputItemParam

            for item in output_items:
                await settle(record(item))

            # Записуємо кожен результат одразу, щоб скасування
            # наступного інструмента не стерло попередній успіх і не
            # залишило виклик без відповіді.
            call: ResponseFunctionToolCall

            for call in tool_calls:
                if not Queues.text_analiz.empty():
                    # Закриваємо всі записані пари викликів і
                    # результатів. Подальші дії за контекстом, який
                    # користувач щойно змінив, пропускаємо.
                    result: FunctionCallOutput = FunctionCallOutput(
                        type="function_call_output",
                        call_id=call.call_id,
                        output="Not executed: new input arrived. Reassess this action with the new message before calling it again.",
                    )
                else:
                    pending[call.call_id] = (
                        "Tool interrupted. Outcome unknown. Check actual state before retrying."
                    )
                    ModeState.set_work(f"tool:{call.name}")
                    if self.policy:
                        result = await self.policy.execute(call)
                    elif self.qwen or len(schemas) != len(Tool.tools_shamas):
                        result = await Tool.execute(
                            call, allowed=frozenset(s["name"] for s in schemas)
                        )
                    else:
                        result = await Tool.execute(call)
                if (
                    result.get("call_id") != call.call_id
                    or result.get("type") != "function_call_output"
                ):
                    raise ValueError("Mismatched tool result")

                if isinstance(result["output"], list):
                    # Байти зображення потрібні лише до наступної
                    # відповіді моделі. У SQLite записуємо текстову
                    # позначку.
                    self.vision_outputs[result["call_id"]] = result
                    result = FunctionCallOutput(
                        type="function_call_output",
                        call_id=result["call_id"],
                        output="Screenshot captured and supplied for visual analysis; image is not retained.",
                    )
                await settle(record(result))

            if local and ModeState.silent and not tool_calls:
                answer: str = "".join(
                    str(i.get("content", "")) for i in output_items
                )
                if answer.strip():
                    await self.notice(answer)
            return bool(tool_calls)
        except Exception, asyncio.CancelledError:
            self.vision_outputs.clear()
            if pending:
                await settle(resolve_pending())
            raise
        finally:
            current_citations.reset(citation_token)
            ModeState.set_work("idle")
            NewMessage.clear()

    @staticmethod
    async def speech_chunk(
        response_id: str, text: str, generation: int
    ) -> None:
        if generation != NewMessage.generation:
            return
        NewMessage.add_text(text)
        meter.mark("first_fragment")
        if not ModeState.silent:
            meter.mark("first_phrase")
        if not ModeState.silent:
            await Queues.tts_queue.put((response_id, text))
