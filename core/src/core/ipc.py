# Служба Core приймає запити Desktop та узгоджує зміну режиму з
# доставкою відповіді.

"""Core's native D-Bus methods/signals and independent local events."""

import asyncio
import logging
from collections.abc import Awaitable, Callable

from dbus_fast.aio import MessageBus
from dbus_fast.errors import DBusError
from dbus_fast.service import method, signal
import numpy as np

from core import meter
from core.components.events import Events
from core.components.mode import ModeState
from senko_protocol.enum import RuntimeMode
from core.components.queues import Queues
from senko_protocol.const import MAX_AUDIO_SIZE
from senko_protocol.pcm import CHANNELS, RATE, Packet
from senko_protocol.dbus import (
    BusClient,
    OperationService,
    CORE_NAME,
    CORE_PATH,
    CORE_INTERFACE,
    DESKTOP_PATH,
    DESKTOP_INTERFACE,
    MAX_PAYLOAD_SIZE,
    request_name,
    sender_desktop,
    track_sender,
)
from senko_protocol.enum import MicrophoneActions
from senko_protocol.typing import AudioArray


type DrainResponse = Callable[[], Awaitable[None]]


class CoreService(OperationService):
    def __init__(self, bus: MessageBus) -> None:
        super().__init__(CORE_INTERFACE)
        self.bus: MessageBus = bus

    @method()
    def Status(self) -> 's':
        return "ready"

    @method()
    def GetMode(self) -> 's':
        return ModeState.mode.value

    @method()
    def GetWorkStatus(self) -> 'ss':
        return [ModeState.activity, ModeState.work_goal]

    @signal()
    def WorkStatus(self, activity: str, goal: str) -> 'ss':
        return [activity, goal]

    @method()
    async def SetMode(self, mode: 's') -> 's':
        try:
            requested: RuntimeMode = RuntimeMode(mode)
        except ValueError:
            raise DBusError(
                "org.senko.Error.InvalidArgument",
                "Use active, silent, or sleep",
            ) from None

        ModeState.requested = None
        await ModeState.request(requested)
        return requested.value

    @method()
    async def InterruptSpeech(self) -> '':
        await Events.on_interrupt.emit()

    @method()
    async def SubmitText(
        self, operation: 's', deadline_ms: 'u', text: 's'
    ) -> 's':
        async def receive() -> str:
            if ModeState.mode != RuntimeMode.ACTIVE:
                raise DBusError(
                    "org.senko.Error.Sleeping",
                    "Text input requires active mode",
                )
            if not text.strip():
                raise DBusError(
                    "org.senko.Error.InvalidArgument", "Text must not be empty"
                )
            if len(text.encode("utf-8")) > MAX_PAYLOAD_SIZE:
                raise DBusError(
                    "org.senko.Error.TooLarge",
                    "Text exceeds the 16 MiB application limit",
                )
            trace: meter.Trace = meter.Trace(
                "text", reply_to=await sender_desktop(self.bus)
            )

            await Queues.text_analiz.put(meter.Input(text, trace))
            return "Text accepted for processing"

        return await self.perform(operation, deadline_ms, receive)

    @method()
    async def SubmitAudio(
        self, operation: 's', deadline_ms: 'u', data: 'ay'
    ) -> 's':
        async def receive() -> str:
            if ModeState.mode != RuntimeMode.ACTIVE:
                raise DBusError(
                    "org.senko.Error.Sleeping",
                    "Audio input requires active mode",
                )
            if len(data) > MAX_AUDIO_SIZE or len(data) % 4:
                raise DBusError(
                    "org.senko.Error.InvalidAudio",
                    "Expected at most 10 MiB of float32 audio",
                )
            audio: AudioArray = np.frombuffer(data, dtype="<f4")
            from senko_protocol.dbus import audio_id

            class Recording(np.ndarray):
                trace: meter.Trace

            audio = audio.view(Recording)
            audio.trace = meter.Trace(
                "voice",
                audio_id(operation),
                reply_to=await sender_desktop(self.bus),
            )

            await Events.on_audio_receiving.emit(audio)
            return "Audio has been processed"

        return await self.perform(operation, deadline_ms, receive)

    @signal()
    def ModeChanged(self, mode: str) -> 's':
        return mode

    @signal()
    def AudioOutput(self, response_id: str, data: bytes) -> 'say':
        if len(data) > MAX_PAYLOAD_SIZE:
            raise ValueError(
                "Reply audio exceeds the 16 MiB application limit"
            )
        return [response_id, data]

    @signal()
    def VoicePhase(self, response_id: str, phase: str) -> 'ss':
        return [response_id, phase]

    @signal()
    def ResponseStarted(self, response_id: str) -> 's':
        return response_id


class CoreIPC:
    def __init__(self, drain_response: DrainResponse | None = None) -> None:
        self.drain_response: DrainResponse | None = drain_response
        self.transition: asyncio.Task[None] | None = None
        self.pending_mode: RuntimeMode | None = None
        self.request_generation: int = 0
        self.preparing_transition: bool = False
        self.service: CoreService | None = None
        self.connection: BusClient = BusClient(self.setup, self.cleanup)
        Events.on_voice_phase.subscribe(self.send_voice_phase)
        Events.on_response_started.subscribe(self.send_response_started)
        Events.on_give_audio.subscribe(self.send_audio_answer)

    async def setup(self, bus: MessageBus) -> None:
        bus.add_message_handler(track_sender)
        self.service = CoreService(bus)
        ModeState.publish = self.publish_mode
        ModeState.publish_work = self.publish_work
        ModeState.request_handler = self.request_mode
        bus.export(CORE_PATH, self.service)
        await request_name(bus, CORE_NAME)

    async def request_mode(self, mode: RuntimeMode) -> None:
        self.request_generation += 1
        generation: int = self.request_generation
        if self.preparing_transition:
            self.pending_mode = None if mode == RuntimeMode.ACTIVE else mode
            return

        if self.transition is not None and not self.transition.done():
            if mode != RuntimeMode.ACTIVE:
                self.pending_mode = mode
                return
            self.transition.cancel()
            await asyncio.gather(self.transition, return_exceptions=True)
            if generation != self.request_generation:
                return
        self.pending_mode = None

        if mode != RuntimeMode.ACTIVE and ModeState.mode == RuntimeMode.ACTIVE:
            self.pending_mode = mode
            self.preparing_transition = True
            try:
                await self.all_desktops("FinishPushToTalk", timeout=3)
            except OSError, EOFError, DBusError, TimeoutError:
                pass
            finally:
                self.preparing_transition = False

            if self.pending_mode is None:
                return
            mode = self.pending_mode

        if (
            mode != RuntimeMode.ACTIVE
            and ModeState.mode != RuntimeMode.SLEEP
            and mode != ModeState.mode
        ):
            self.pending_mode = mode
            self.transition = asyncio.create_task(self.finish_then_switch())
            return
        self.pending_mode = None
        ModeState.set(mode)

    async def finish_then_switch(self) -> None:
        try:
            while True:
                generation: int = ModeState.input_generation
                if self.drain_response is not None:
                    await self.drain_response()
                if ModeState.mode == RuntimeMode.ACTIVE:
                    await self.all_desktops(
                        "WaitPlayback", timeout=300, cancellable=True
                    )
                # Під час відтворення може надійти новий запит. Перед
                # призупиненням обробників чекаємо й на завершення
                # відповіді на нього.
                if self.drain_response is None or (
                    generation == ModeState.input_generation
                    and Queues.text_analiz.empty()
                    and Queues.audio_queue.empty()
                ):
                    break
        except (OSError, EOFError, DBusError, TimeoutError) as error:
            logging.getLogger(__name__).warning(
                "Cannot finish playback before mode change: %s", error
            )

        if self.pending_mode is not None:
            target: RuntimeMode = self.pending_mode
            self.pending_mode = None
            if target == RuntimeMode.SLEEP and ModeState.background_pending:
                target = RuntimeMode.SILENT
            ModeState.set(target)

    def publish_mode(self, mode: RuntimeMode) -> None:
        if self.service is not None:
            self.service.ModeChanged(mode.value)

    def publish_work(self, activity: str, goal: str) -> None:
        if self.service is not None:
            self.service.WorkStatus(activity, goal)

    async def cleanup(self) -> None:
        ModeState.publish_work = None
        ModeState.publish = None
        ModeState.request_handler = None

        if self.transition is not None:
            self.transition.cancel()
            await asyncio.gather(self.transition, return_exceptions=True)
            self.transition = None
        self.pending_mode = None
        if self.service is not None:
            await self.service.close()
            self.service = None

    def start(self) -> None:
        self.connection.start()

    async def close(self) -> None:
        Events.on_voice_phase.unsubscribe(self.send_voice_phase)
        Events.on_response_started.unsubscribe(self.send_response_started)
        Events.on_give_audio.unsubscribe(self.send_audio_answer)
        await self.connection.stop()

    async def all_desktops(
        self, member: str, *, timeout: int, cancellable: bool = False
    ) -> None:
        # Режим спільний для всіх клієнтів. Перед перемиканням чекаємо
        # на завершення відтворення в кожного.
        async def call(name: str) -> None:
            try:
                await self.connection.call(
                    name,
                    DESKTOP_PATH,
                    DESKTOP_INTERFACE,
                    member,
                    timeout=timeout,
                    cancellable=cancellable,
                )
            except (OSError, EOFError, DBusError, TimeoutError) as error:
                logging.getLogger(__name__).warning(
                    "%s failed for %s: %s", member, name, error
                )

        await asyncio.gather(
            *(call(name) for name in await self.connection.desktops())
        )

    async def destination(self, response: str = "") -> str | None:
        if isinstance(response, meter.ResponseId):
            return response.reply_to
        if not response:
            trace: meter.Trace | None = meter.current.get()
            if trace and trace.reply_to:
                return trace.reply_to
        names: list[str] = await self.connection.desktops()
        return names[0] if len(names) == 1 else None

    async def require_destination(self, response: str = "") -> str:
        name: str | None = await self.destination(response)
        if name is None:
            raise ConnectionError("No unambiguous Desktop for this request")
        return name

    async def capture_screen(self) -> bytes:
        result: list[bytes] = await self.connection.call(
            await self.require_destination(),
            DESKTOP_PATH,
            DESKTOP_INTERFACE,
            "CaptureScreen",
            timeout=30,
            cancellable=True,
        )
        data: bytes = bytes(result[0])
        if len(data) > MAX_PAYLOAD_SIZE or not data.startswith(
            b"\x89PNG\r\n\x1a\n"
        ):
            raise ValueError(
                "Desktop returned an invalid or oversized screenshot"
            )
        return data

    async def set_microphone(
        self, action: MicrophoneActions
    ) -> dict[str, bool]:
        result: list[bool] = await self.connection.call(
            await self.require_destination(),
            DESKTOP_PATH,
            DESKTOP_INTERFACE,
            "SetMicrophone",
            "s",
            [action.name.lower()],
            cancellable=True,
        )
        return dict(zip(("enabled", "active"), result))

    async def reply_signal(
        self, response_id: str, member: str, signature: str, *args: str | bytes
    ) -> None:
        if (
            ModeState.mode != RuntimeMode.ACTIVE
            or self.service is None
            or not self.connection.ready.is_set()
        ):
            return
        try:
            # Визначаємо одержувача до синтезу, щоб після нового входу в
            # систему користувач не отримав хвіст чужої відповіді.
            if (
                member == "ResponseStarted"
                and isinstance(response_id, meter.ResponseId)
                and not response_id.reply_to
            ):
                names: list[str] = await self.connection.desktops()
                if len(names) == 1:
                    response_id.reply_to = names[0]
            name: str | None = await self.destination(response_id)
            if name:
                await self.connection.send_signal(
                    name, member, signature, [str(response_id), *args]
                )
        except (OSError, EOFError, DBusError, TimeoutError) as error:
            logging.getLogger(__name__).warning(
                "Cannot deliver %s: %s", member, error
            )

    async def send_voice_phase(self, response_id: str, phase: str) -> None:
        await self.reply_signal(response_id, "VoicePhase", "ss", phase)

    async def send_response_started(self, response_id: str) -> None:
        await self.reply_signal(response_id, "ResponseStarted", "s")

    async def send_audio_answer(self, response_id: str, answer: bytes) -> None:
        if len(answer) > MAX_PAYLOAD_SIZE:
            raise ValueError(
                "Reply audio exceeds the 16 MiB application limit"
            )
        await self.reply_signal(response_id, "AudioOutput", "say", answer)

    async def send_pcm(self, packet: Packet) -> None:
        from senko import NewMessage

        if packet.action != "cancel" and (
            ModeState.mode != RuntimeMode.ACTIVE
            or packet.generation != NewMessage.generation
        ):
            raise ConnectionError("Stale speech")
        await self.connection.call(
            await self.require_destination(packet.response),
            DESKTOP_PATH,
            DESKTOP_INTERFACE,
            "StreamPCM",
            "ssuusuuay",
            [
                str(packet.response),
                packet.stream,
                packet.generation,
                packet.sequence,
                packet.action,
                RATE,
                CHANNELS,
                packet.data,
            ],
            timeout=2 if packet.action == "cancel" else 45,
            cancellable=True,
        )
