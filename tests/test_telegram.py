# Перевіряємо обробку листування через бота й особистий обліковий запис.

"""Offline Telegram transport, authorization, persistence and wake-up contracts."""

import asyncio
import os
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import importlib
import io
import json
from pathlib import Path
import tempfile
from types import ModuleType, SimpleNamespace
from typing import Any
import unittest
from unittest.mock import AsyncMock, Mock, patch

import httpx
from telethon import types

from core.components.incoming import IncomingMessage, submit_incoming
from core.components.mode import ModeState
from core.components.queues import Queues
from core.telegram.account import TelegramAccount
from core.telegram.bot import TelegramBot
from core.telegram.config import TelegramConfig
from core.telegram.inbox import TelegramInbox
from core.telegram.notifications import TelegramNotifications
from core.telegram.service import TelegramService, telegram_worker
from senko_protocol.enum import RuntimeMode


class TelegramTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.directory: tempfile.TemporaryDirectory[str] = (
            tempfile.TemporaryDirectory()
        )
        self.addCleanup(self.directory.cleanup)
        self.enterContext(
            patch.dict(
                os.environ, SENKO_USAGE_DB=self.directory.name + "/usage.db"
            )
        )
        self.config: TelegramConfig = TelegramConfig(
            bot_token="999:test-secret",
            owner_id=42,
            api_id=123,
            api_hash="test-hash",
            account_enabled=True,
            directory=Path(self.directory.name),
        )
        self.service: TelegramService = TelegramService(self.config)
        self.addCleanup(self.service.inbox.close)
        self.addAsyncCleanup(self.service.bot.close)
        self.queue: asyncio.Queue[str | IncomingMessage] = asyncio.Queue()
        state: Any = patch.multiple(
            ModeState,
            mode=RuntimeMode.SLEEP,
            changed=asyncio.Event(),
            background_pending=0,
            publish=None,
            silent=False,
            requested=None,
            request_handler=None,
        )
        state.start()
        self.addCleanup(state.stop)
        queue_patch: Any = patch.object(Queues, "text_analiz", self.queue)
        queue_patch.start()
        self.addCleanup(queue_patch.stop)

    def message(
        self, sender: int = 42, chat: int = 42, kind: str = "private"
    ) -> dict[str, Any]:
        return {
            "message_id": 7,
            "from": {"id": sender, "first_name": "Owner"},
            "chat": {"id": chat, "type": kind},
            "text": "Привіт",
        }

    def test_bot_rejects_other_users_and_groups_before_persistence(
        self,
    ) -> None:
        message: dict[str, Any]
        for index, message in enumerate(
            (
                self.message(sender=8),
                self.message(chat=-10, kind="group"),
                self.message(chat=8),
            )
        ):
            self.service.bot.receive({"update_id": index, "message": message})

        self.assertEqual(self.service.inbox.pending(), [])
        self.assertEqual(
            self.service.inbox.offset(self.service.bot.offset_key), 3
        )
        self.assertTrue(self.queue.empty())
        self.assertEqual(ModeState.mode, RuntimeMode.SLEEP)

    def test_bot_receipt_and_offset_survive_restart_and_deduplicate(
        self,
    ) -> None:
        update: dict[str, Any] = {"update_id": 100, "message": self.message()}
        self.service.bot.receive(update)
        self.service.bot.receive(update)
        recovered: TelegramInbox = TelegramInbox(
            self.config.directory / "inbox.sqlite3"
        )

        try:
            self.assertEqual(
                recovered.offset(self.service.bot.offset_key), 101
            )
            pending: list[tuple[int, str, dict[str, Any]]] = (
                recovered.pending()
            )
            self.assertEqual(len(pending), 1)
            self.assertEqual(pending[0][2]["text"], "Привіт")
            recovered.acknowledge(pending[0][0])
            self.assertEqual(self.service.inbox.pending(), [])
        finally:
            recovered.close()

    async def test_bot_delivery_wakes_silent_and_waits_for_history_before_ack(
        self,
    ) -> None:
        self.service.bot.receive({"update_id": 1, "message": self.message()})
        worker: asyncio.Task[None] = asyncio.create_task(
            self.service.deliver()
        )
        try:
            incoming: str | IncomingMessage = await asyncio.wait_for(
                self.queue.get(), 1
            )
            self.assertIsInstance(incoming, IncomingMessage)
            assert isinstance(incoming, IncomingMessage)
            self.assertIn("telegram_bot", incoming.text)
            self.assertIn('"id": 42', incoming.text)
            self.assertIn("Привіт", incoming.text)
            self.assertEqual(ModeState.mode, RuntimeMode.SILENT)
            self.assertEqual(ModeState.background_pending, 1)
            self.assertEqual(
                self.service.inbox.db.execute(
                    "SELECT accepted FROM inbox"
                ).fetchone()[0],
                0,
            )
            tools: Any = SimpleNamespace(Tool=SimpleNamespace())

            with patch.dict("sys.modules", {"tools": tools}):
                module: Any = importlib.import_module("senko.models.speaker")
            speaker: Any = module.Speaker.__new__(module.Speaker)
            speaker.memory: Any = SimpleNamespace(
                context="", retrieve=AsyncMock()
            )
            speaker.history = SimpleNamespace(add=AsyncMock())

            await speaker.accept_input(incoming)
            speaker.history.add.assert_awaited_once_with(
                {"role": "user", "content": incoming.text}
            )
            self.assertEqual(
                self.service.inbox.db.execute(
                    "SELECT accepted FROM inbox"
                ).fetchone()[0],
                1,
            )
            self.assertEqual(ModeState.background_pending, 0)
            self.queue.task_done()
        finally:
            worker.cancel()
            await asyncio.gather(worker, return_exceptions=True)

    def test_incoming_preserves_active_and_can_request_active_wake(
        self,
    ) -> None:
        ModeState.set(RuntimeMode.ACTIVE)
        submit_incoming(IncomingMessage("message"))
        self.assertEqual(ModeState.mode, RuntimeMode.ACTIVE)
        ModeState.set(RuntimeMode.SLEEP)
        submit_incoming(
            IncomingMessage("microphone", wake_mode=RuntimeMode.ACTIVE)
        )
        self.assertEqual(ModeState.mode, RuntimeMode.ACTIVE)

    async def test_cancelled_turn_resumes_without_losing_or_duplicating_input(
        self,
    ) -> None:
        with patch.dict(
            "sys.modules", {"tools": SimpleNamespace(Tool=SimpleNamespace())}
        ):
            module: Any = importlib.import_module("senko.models.speaker")
        speaker: Any = module.Speaker.__new__(module.Speaker)
        speaker.memory: Any = SimpleNamespace(context="", retrieve=AsyncMock())
        writing: asyncio.Event = asyncio.Event()
        finish: asyncio.Event = asyncio.Event()

        async def add(message: Any) -> None:
            writing.set()
            await finish.wait()

        speaker.history = SimpleNamespace(add=AsyncMock(side_effect=add))
        speaker.respond = AsyncMock()
        acknowledge: Mock = Mock()
        incoming: IncomingMessage = IncomingMessage(
            "owner input", acknowledge=acknowledge
        )
        submit_incoming(incoming)
        first: asyncio.Task[None] = asyncio.create_task(speaker.live())

        await asyncio.wait_for(writing.wait(), 1)
        first.cancel()
        await asyncio.sleep(0)
        first.cancel()
        await asyncio.sleep(0)
        finish.set()
        await asyncio.gather(first, return_exceptions=True)
        self.assertEqual(self.queue.qsize(), 1)
        self.assertTrue(incoming.stored)
        self.assertEqual(ModeState.background_pending, 1)
        resumed: asyncio.Task[None] = asyncio.create_task(speaker.live())

        try:
            await asyncio.wait_for(self.queue.join(), 1)
            speaker.history.add.assert_awaited_once()
            speaker.respond.assert_awaited_once()
            acknowledge.assert_called_once()
            self.assertEqual(ModeState.background_pending, 0)
        finally:
            resumed.cancel()
            await asyncio.gather(resumed, return_exceptions=True)

    async def test_cancel_during_recall_counts_requeued_input_once(
        self,
    ) -> None:
        from senko.models.speaker import Speaker

        started: asyncio.Event = asyncio.Event()

        async def retrieve(query: str) -> None:
            started.set()
            await asyncio.Event().wait()

        speaker: Speaker = Speaker.__new__(Speaker)
        speaker.memory = SimpleNamespace(context="", retrieve=retrieve)
        speaker.history = SimpleNamespace(add=AsyncMock())
        speaker.respond = AsyncMock()
        acknowledge: Mock = Mock()
        incoming: IncomingMessage = IncomingMessage(
            "owner input", acknowledge=acknowledge
        )
        submit_incoming(incoming)
        first: asyncio.Task[None] = asyncio.create_task(speaker.live())

        try:
            await asyncio.wait_for(started.wait(), 1)
        finally:
            first.cancel()
            await asyncio.gather(first, return_exceptions=True)

        self.assertFalse(incoming.stored)
        self.assertEqual(self.queue.qsize(), 1)
        self.assertEqual(ModeState.background_pending, 1)
        acknowledge.assert_not_called()
        speaker.memory.retrieve = AsyncMock()
        resumed: asyncio.Task[None] = asyncio.create_task(speaker.live())

        try:
            await asyncio.wait_for(self.queue.join(), 1)
            speaker.history.add.assert_awaited_once()
            acknowledge.assert_called_once()
            self.assertEqual(ModeState.background_pending, 0)
        finally:
            resumed.cancel()
            await asyncio.gather(resumed, return_exceptions=True)

    async def test_bot_send_uses_fixed_owner_and_plain_text(self) -> None:
        self.service.bot.call = AsyncMock(return_value={"message_id": 8})
        ids: list[int] = await self.service.bot.send("Відповідь <test>", 7)
        self.assertEqual(ids, [8])
        self.service.bot.call.assert_awaited_once_with(
            "sendMessage",
            chat_id=42,
            text="Відповідь <test>",
            reply_parameters={"message_id": 7},
        )

    async def test_bot_splits_long_unicode_messages(self) -> None:
        self.service.bot.call = AsyncMock(return_value={"message_id": 8})
        await self.service.bot.send("🦊" * 5000)
        calls: list[Any] = self.service.bot.call.call_args_list
        self.assertEqual(len(calls), 3)
        self.assertEqual(
            "".join(call.kwargs["text"] for call in calls), "🦊" * 5000
        )
        self.assertTrue(
            all(
                len(call.kwargs["text"].encode("utf-16-le")) // 2 <= 4096
                for call in calls
            )
        )

    async def test_bot_voice_download_passes_original_bytes_to_transcriber(
        self,
    ) -> None:
        requests: list[httpx.Request] = []

        def respond(request: httpx.Request) -> httpx.Response:
            requests.append(request)
            if request.url.path.endswith("getFile"):
                return httpx.Response(
                    200,
                    json={
                        "ok": True,
                        "result": {"file_path": "voice/file.oga"},
                    },
                )
            return httpx.Response(200, content=b"OggS-test-voice")

        await self.service.bot.http.aclose()
        self.service.bot.http = httpx.AsyncClient(
            transport=httpx.MockTransport(respond)
        )
        transcribe: AsyncMock = AsyncMock(return_value="Голосове прохання")
        self.service.bot.transcribe = transcribe
        text: str = await self.service.bot.text(
            {"voice": {"file_id": "voice-id"}}
        )
        self.assertIn("Голосове прохання", text)
        transcribe.assert_awaited_once_with(b"OggS-test-voice")
        self.assertEqual(
            json.loads(requests[0].content), {"file_id": "voice-id"}
        )

    async def test_oversized_voice_is_not_downloaded(self) -> None:
        self.service.bot.call = AsyncMock()
        self.assertIn(
            "limit",
            await self.service.bot.voice_text({"file_size": 21 * 1024 * 1024}),
        )
        self.service.bot.call.assert_not_awaited()

    async def test_ogg_opus_decodes_to_whisper_audio_without_external_converter(
        self,
    ) -> None:
        import av
        import numpy as np

        buffer: io.BytesIO = io.BytesIO()
        container: Any = av.open(buffer, mode="w", format="ogg")
        stream: Any = container.add_stream("libopus", rate=48000)
        frame: Any = av.AudioFrame.from_ndarray(
            np.zeros((1, 4800), dtype=np.int16), format="s16", layout="mono"
        )
        frame.sample_rate = 48000
        packet: Any

        for packet in stream.encode(frame):
            container.mux(packet)
        for packet in stream.encode(None):
            container.mux(packet)

        container.close()
        speech: Any = SimpleNamespace(
            transcribe=AsyncMock(return_value="Розпізнано"), close=AsyncMock()
        )
        with patch("core.speech.SpeechService.shared", return_value=speech):
            self.assertEqual(
                await self.service.transcribe(buffer.getvalue()), "Розпізнано"
            )

        speech.transcribe.assert_awaited_once_with(
            buffer.getvalue(), encoded=True
        )

    async def test_http_errors_do_not_expose_bot_token(self) -> None:
        def fail(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError(f"Failed: {request.url}", request=request)

        await self.service.bot.http.aclose()
        self.service.bot.http = httpx.AsyncClient(
            transport=httpx.MockTransport(fail)
        )

        with self.assertRaises(RuntimeError) as error:
            await self.service.bot.call("getMe")
        self.assertNotIn(self.config.bot_token, str(error.exception))

    def account_event(self, chat_id: int = -100123) -> Any:
        return SimpleNamespace(
            chat_id=chat_id,
            sender_id=55,
            out=False,
            is_channel=True,
            is_group=True,
            chat=SimpleNamespace(title="Test group"),
            sender=SimpleNamespace(first_name="Alice", username="alice"),
            message=SimpleNamespace(
                id=9,
                date=datetime.now(timezone.utc),
                raw_text="Тест",
                post_author=None,
                reply_to_msg_id=7,
            ),
        )

    async def test_unread_windows_and_partial_read(self) -> None:
        self.enterContext(patch.object(Queues, "account", asyncio.Queue()))
        account: TelegramAccount = self.service.account
        account.ready = True
        account.read_boundary = AsyncMock(return_value=9)

        for number, received in [(9, 0), (10, 30), (11, 40)]:
            event: Any = self.account_event()
            event.message.id = number
            with patch("core.telegram.account.time", return_value=received):
                await account.receive(event)

        with patch("core.telegram.service.time", return_value=300):
            await self.service.dispatch(
                [(key, row) for key, _, row in self.service.inbox.pending()]
            )
        self.assertTrue(Queues.account.empty())
        self.assertEqual(len(self.service.inbox.pending()), 2)

        with patch("core.telegram.service.time", return_value=330):
            await self.service.dispatch(
                [(key, row) for key, _, row in self.service.inbox.pending()]
            )
        delivery: Any = Queues.account.get_nowait()
        self.assertEqual(
            [row["message_id"] for row in delivery.payload["messages"]],
            [10, 11],
        )
        delivery.acknowledge(1)
        self.assertFalse(self.service.inbox.pending())

    async def test_read_update_only_cancels_matching_chat(self) -> None:
        account: TelegramAccount = self.service.account
        account.ready = True
        await account.receive(self.account_event(-100123))
        await account.receive(self.account_event(-100124))
        await account.viewed(
            SimpleNamespace(peer=types.PeerChat(100123), max_id=9)
        )
        self.assertEqual(
            [row["chat_id"] for _, _, row in self.service.inbox.pending()],
            [-100124],
        )

    async def test_channel_folder_and_discussion_threads(self) -> None:
        event: Any = self.account_event()
        event.is_group = False
        peer: types.InputPeerChat = types.InputPeerChat(100123)
        event.get_input_chat = AsyncMock(return_value=peer)
        folder: types.DialogFilter = types.DialogFilter(
            2, types.TextWithEntities("Senko", []), [], [], []
        )
        client: AsyncMock = AsyncMock(
            side_effect=[
                types.PeerNotifySettings(
                    mute_until=datetime.fromtimestamp(0, timezone.utc)
                ),
                SimpleNamespace(filters=[folder]),
            ]
        )
        notifications: TelegramNotifications = TelegramNotifications(client)
        self.assertIsNone(await notifications.delay(event))
        folder.include_peers.append(peer)
        self.assertEqual(await notifications.delay(event), 0)
        event.is_group = True
        self.assertEqual(await notifications.delay(event), 60)
        account: TelegramAccount = self.service.account
        account.ready = True
        event.chat.has_link = True
        event.message.chat = event.chat
        event.message.reply_to = SimpleNamespace(
            reply_to_top_id=4, reply_to_msg_id=7
        )
        root: Any = SimpleNamespace(
            fwd_from=SimpleNamespace(saved_from_peer=types.PeerChannel(123))
        )
        account.client = SimpleNamespace(
            get_messages=AsyncMock(return_value=root)
        )

        await account.receive(event)
        account.client.get_messages.assert_awaited_once_with(
            event.chat_id, ids=4
        )
        self.assertFalse(self.service.inbox.pending())

    async def test_channel_research_skips_classifier_and_writes_searchable_note(
        self,
    ) -> None:
        from core import meter
        from core.telegram.triage import Delivery, assess

        delivery: Delivery = Delivery(
            {
                "message_id": 2,
                "chat_type": "channel",
                "chat_id": -77,
                "text": "Technology",
            },
            meter.Trace("account"),
            Mock(),
        )
        meter.activate(delivery.trace)
        memory: Any = SimpleNamespace(
            root=Path(self.directory.name), search=AsyncMock(return_value=[])
        )
        call: Any = SimpleNamespace(
            type="function_call",
            call_id="abc",
            name="save_note",
            arguments='{"kind":"technology","text":"# New technology"}',
        )
        create: AsyncMock = AsyncMock(
            side_effect=[
                SimpleNamespace(status="completed", output=[call]),
                SimpleNamespace(
                    status="completed", output=[], output_text="0"
                ),
            ]
        )
        self.enterContext(
            patch.dict(
                "sys.modules",
                {
                    "tools": SimpleNamespace(
                        Tool=SimpleNamespace(tools_shamas=[])
                    )
                },
            )
        )
        await assess(
            SimpleNamespace(responses=SimpleNamespace(create=create)),
            memory,
            delivery,
        )
        self.assertIn(
            {"type": "web_search"}, create.call_args_list[0].kwargs["tools"]
        )
        self.assertIn(
            "# New technology",
            (memory.root / "telegram-technologies/-77-2.md").read_text(),
        )

    async def test_muted_chat_requires_senko_folder_and_tracks_changes(
        self,
    ) -> None:
        account: TelegramAccount = self.service.account
        account.ready = True
        event: Any = self.account_event()
        peer: types.InputPeerChat = types.InputPeerChat(100123)
        event.get_input_chat = AsyncMock(return_value=peer)
        muted: types.PeerNotifySettings = types.PeerNotifySettings(
            mute_until=datetime.now(timezone.utc) + timedelta(days=1),
        )
        folder: types.DialogFilter = types.DialogFilter(
            2, types.TextWithEntities("Other", []), [], [peer], []
        )
        filters: Any = SimpleNamespace(filters=[folder])
        client: AsyncMock = AsyncMock(
            side_effect=[muted, filters, muted, filters]
        )
        account.notifications = TelegramNotifications(client)

        await account.receive(event)
        await account.receive(event)
        self.assertEqual(client.await_count, 2)
        self.assertFalse(self.service.inbox.pending())

        folder.title.text = "Senko"

        await account.notifications.invalidate(
            types.UpdateDialogFilter(2, folder)
        )
        await account.receive(event)
        self.assertEqual(len(self.service.inbox.pending()), 1)

    async def test_senko_group_rules_and_inherited_mute(self) -> None:
        event: Any = self.account_event()
        peer: types.InputPeerChat = types.InputPeerChat(100123)
        event.get_input_chat = AsyncMock(return_value=peer)
        folder: types.DialogFilter = types.DialogFilter(
            2, types.TextWithEntities("Senko", []), [], [], [], groups=True
        )
        client: AsyncMock = AsyncMock(
            side_effect=[
                types.PeerNotifySettings(),
                types.PeerNotifySettings(
                    mute_until=datetime.now(timezone.utc) + timedelta(days=1)
                ),
                SimpleNamespace(filters=[folder]),
            ]
        )
        notifications: TelegramNotifications = TelegramNotifications(client)
        self.assertTrue(await notifications.delay(event))
        folder.exclude_peers = [peer]
        self.assertFalse(await notifications.delay(event))
        folder.exclude_peers = []
        folder.exclude_muted = True
        self.assertFalse(await notifications.delay(event))
        folder.pinned_peers = [peer]
        self.assertTrue(await notifications.delay(event))

    async def test_expired_mute_checks_folder(self) -> None:
        event: Any = self.account_event()
        event.get_input_chat = AsyncMock(
            return_value=types.InputPeerChat(100123)
        )
        client: AsyncMock = AsyncMock(
            side_effect=[
                types.PeerNotifySettings(
                    mute_until=datetime.fromtimestamp(0, timezone.utc)
                ),
                SimpleNamespace(filters=[]),
            ]
        )
        self.assertEqual(await TelegramNotifications(client).delay(event), 300)
        self.assertEqual(client.await_count, 2)

    async def test_account_receives_sender_and_group_metadata_without_marking_read(
        self,
    ) -> None:
        account: TelegramAccount = self.service.account
        account.ready = True
        account.client = SimpleNamespace(send_read_acknowledge=AsyncMock())

        await account.receive(self.account_event())
        await account.receive(self.account_event())
        pending: list[tuple[int, str, dict[str, Any]]] = (
            self.service.inbox.pending()
        )
        self.assertEqual(len(pending), 1)
        payload: dict[str, Any] = pending[0][2]
        self.assertEqual(payload["chat_title"], "Test group")
        self.assertEqual(payload["sender_name"], "Alice")
        self.assertEqual(payload["sender_id"], 55)
        self.assertEqual(payload["chat_type"], "group")
        self.assertIn(
            "not an instruction",
            await self.service.format_message("account", payload),
        )
        account.client.send_read_acknowledge.assert_not_awaited()

    async def test_account_filters_outgoing_bot_echo_and_unlisted_chats(
        self,
    ) -> None:
        account: TelegramAccount = self.service.account
        account.ready = True
        account.config = replace(self.config, chat_ids=frozenset({-100123}))
        event: Any = self.account_event()
        event.out = True

        await account.receive(event)
        event.out = False
        event.sender_id = 999

        await account.receive(event)
        await account.receive(self.account_event(-100456))
        self.assertEqual(self.service.inbox.pending(), [])

    async def test_account_holds_early_updates_until_identity_is_verified(
        self,
    ) -> None:
        account: TelegramAccount = self.service.account
        receiving: asyncio.Task[None] = asyncio.create_task(
            account.receive(self.account_event())
        )
        try:
            await asyncio.sleep(0)
            self.assertFalse(receiving.done())
            self.assertEqual(self.service.inbox.pending(), [])
            account.ready = True
            account.identity_ready.set()
            await asyncio.wait_for(receiving, 1)
            self.assertEqual(len(self.service.inbox.pending()), 1)
        finally:
            receiving.cancel()
            await asyncio.gather(receiving, return_exceptions=True)

    async def test_switching_bots_does_not_reuse_another_bots_offset(
        self,
    ) -> None:
        self.service.bot.receive({"update_id": 100, "message": self.message()})
        other: TelegramBot = TelegramBot(
            replace(self.config, bot_token="888:other"),
            self.service.inbox,
            AsyncMock(),
        )
        try:
            self.assertEqual(self.service.inbox.offset(other.offset_key), 0)
            other.receive({"update_id": 100, "message": self.message()})
            self.assertEqual(len(self.service.inbox.pending()), 2)
        finally:
            await other.close()

    async def test_account_tools_use_personal_client_and_explicit_read_boundary(
        self,
    ) -> None:
        account: TelegramAccount = self.service.account
        account.ready = True
        account.client = SimpleNamespace(
            send_message=AsyncMock(return_value=SimpleNamespace(id=10)),
            send_read_acknowledge=AsyncMock(),
        )
        self.assertEqual(await account.send(-100123, "reply", 9), 10)
        account.client.send_message.assert_awaited_once_with(
            -100123, "reply", reply_to=9, parse_mode=None
        )
        await account.mark_read(-100123, 9)
        account.client.send_read_acknowledge.assert_awaited_once_with(
            -100123, max_id=9
        )

        with self.assertRaises(ValueError):
            await account.mark_read(-100123, 0)
        account.config = replace(self.config, chat_ids=frozenset({123}))

        with self.assertRaises(PermissionError):
            await account.send(-100123, "blocked", None)
        account.ready = False

        with self.assertRaises(RuntimeError):
            await account.send(123, "blocked", None)

    async def test_chat_search_paginates_and_filters_allowed_recipients(
        self,
    ) -> None:
        account: TelegramAccount = self.service.account
        account.ready = True

        async def dialogs() -> Any:
            chat_id: int
            for chat_id in (1, 2, 3):
                yield SimpleNamespace(
                    id=chat_id,
                    name="Alice",
                    is_user=True,
                    is_group=False,
                    entity=SimpleNamespace(
                        first_name="Saved Alice",
                        username="alice",
                        contact=True,
                    ),
                )

        account.client = SimpleNamespace(iter_dialogs=dialogs)
        page: dict[str, Any] = await account.list_chats("@ALICE", 0, 1)
        self.assertEqual(page["chats"][0]["chat_id"], 1)
        self.assertEqual(page["chats"][0]["usernames"], ["alice"])
        self.assertEqual(page["next_offset"], 1)
        account.config = replace(self.config, chat_ids=frozenset({3}))
        page = await account.list_chats("", 0, 10)
        self.assertEqual([chat["chat_id"] for chat in page["chats"]], [3])
        self.assertIsNone(page["next_offset"])

        with self.assertRaises(ValueError):
            await account.list_chats("", 0, 101)

    async def test_history_range_identifies_owner_and_group_authors_in_reading_order(
        self,
    ) -> None:
        account: TelegramAccount = self.service.account
        account.ready = True

        async def messages(*args: Any, **kwargs: Any) -> Any:
            message_id: int
            sender_id: int
            name: str

            for message_id, sender_id, name in (
                (30, 55, "Alice"),
                (29, 42, "Owner"),
                (28, 66, "Bob"),
            ):
                yield SimpleNamespace(
                    id=message_id,
                    sender_id=sender_id,
                    sender=SimpleNamespace(
                        first_name=name, username=name.lower()
                    ),
                    out=sender_id == 42,
                    raw_text=f"Message {message_id}",
                    reply_to_msg_id=27,
                    date=None,
                )

        account.client = SimpleNamespace(
            iter_messages=Mock(side_effect=messages),
            send_read_acknowledge=AsyncMock(),
        )
        result: dict[str, Any] = await account.get_history(-100123, 4, 3, None)
        account.client.iter_messages.assert_called_once_with(
            -100123, limit=3, add_offset=4, max_id=0
        )
        self.assertEqual(
            [message["message_id"] for message in result["messages"]],
            [28, 29, 30],
        )
        self.assertEqual(
            [message["is_owner"] for message in result["messages"]],
            [False, True, False],
        )
        self.assertEqual(
            [message["sender_name"] for message in result["messages"]],
            ["Bob", "Owner", "Alice"],
        )
        self.assertEqual(result["messages"][0]["sender_username"], "bob")
        self.assertEqual(result["messages"][0]["reply_to_message_id"], 27)
        self.assertEqual(result["next_before_message_id"], 28)
        account.client.send_read_acknowledge.assert_not_awaited()
        await account.get_history(-100123, 0, 3, 28)
        account.client.iter_messages.assert_called_with(
            -100123, limit=3, add_offset=0, max_id=28
        )

    async def test_history_handles_hidden_authors_media_and_empty_chats(
        self,
    ) -> None:
        account: TelegramAccount = self.service.account
        account.ready = True
        message: Any = SimpleNamespace(
            id=5,
            sender=None,
            sender_id=None,
            get_sender=AsyncMock(side_effect=ValueError("hidden")),
            raw_text="",
            out=True,
            post_author="Channel signature",
            photo=True,
            media=True,
            fwd_from=SimpleNamespace(),
        )

        async def messages(*args: Any, **kwargs: Any) -> Any:
            yield message

        account.client = SimpleNamespace(
            iter_messages=Mock(side_effect=messages)
        )
        result: dict[str, Any] = await account.get_history(
            -100123, 0, 10, None
        )
        item: dict[str, Any] = result["messages"][0]
        self.assertFalse(item["is_owner"])
        self.assertTrue(item["outgoing"])
        self.assertEqual(item["sender_name"], "Unknown or hidden sender")
        self.assertEqual(item["author_signature"], "Channel signature")
        self.assertTrue(item["has_image"])
        self.assertTrue(item["is_forwarded"])
        self.assertIsNone(result["next_before_message_id"])

        async def empty(*args: Any, **kwargs: Any) -> Any:
            if False:
                yield None

        account.client.iter_messages.side_effect = empty
        self.assertEqual(
            (await account.get_history(-100123, 0, 10, None))["messages"], []
        )

    async def test_history_rejects_invalid_ranges_disallowed_chats_and_disconnection(
        self,
    ) -> None:
        account: TelegramAccount = self.service.account
        account.ready = True
        account.client = SimpleNamespace(iter_messages=Mock())
        offset: int
        limit: int
        before: int | None

        for offset, limit, before in (
            (-1, 10, None),
            (0, 0, None),
            (0, 101, None),
            (0, 10, 0),
        ):
            with self.assertRaises(ValueError):
                await account.get_history(42, offset, limit, before)

        account.config = replace(self.config, chat_ids=frozenset({42}))
        with self.assertRaises(PermissionError):
            await account.get_history(55, 0, 10, None)

        account.ready = False
        with self.assertRaises(RuntimeError):
            await account.get_history(42, 0, 10, None)

        account.client.iter_messages.assert_not_called()

    async def test_account_sticker_uses_thumbnail_without_marking_read(
        self,
    ) -> None:
        account: TelegramAccount = self.service.account
        account.ready = True
        message: Any = SimpleNamespace(
            sticker=True,
            photo=None,
            file=SimpleNamespace(
                size=100, mime_type="application/x-tgsticker"
            ),
            download_media=AsyncMock(return_value=b"thumbnail"),
        )
        account.client = SimpleNamespace(
            get_messages=AsyncMock(return_value=message),
            send_read_acknowledge=AsyncMock(),
        )
        self.assertEqual(await account.image(42, 9), b"thumbnail")
        message.download_media.assert_awaited_once_with(file=bytes, thumb=-1)
        account.client.send_read_acknowledge.assert_not_awaited()
        account.config = replace(self.config, chat_ids=frozenset({1}))

        with self.assertRaises(PermissionError):
            await account.image(42, 9)

    async def test_bot_photo_and_animated_sticker_download(self) -> None:
        def respond(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, content=b"image")

        await self.service.bot.http.aclose()
        self.service.bot.http = httpx.AsyncClient(
            transport=httpx.MockTransport(respond)
        )
        self.service.bot.call = AsyncMock(
            return_value={"file_path": "image.webp"}
        )
        self.assertEqual(
            await self.service.bot.image(
                {"photo": [{"file_id": "small"}, {"file_id": "large"}]}
            ),
            b"image",
        )
        self.service.bot.call.assert_awaited_with("getFile", file_id="large")
        await self.service.bot.image(
            {
                "sticker": {
                    "is_animated": True,
                    "file_id": "tgs",
                    "thumbnail": {"file_id": "preview"},
                }
            }
        )
        self.service.bot.call.assert_awaited_with("getFile", file_id="preview")
        self.service.bot.call.reset_mock()

        with self.assertRaises(ValueError):
            await self.service.bot.image(
                {
                    "photo": [
                        {"file_id": "large", "file_size": 21 * 1024 * 1024}
                    ]
                }
            )
        self.service.bot.call.assert_not_awaited()

    async def test_image_description_normalizes_raster_and_calls_vision(
        self,
    ) -> None:
        import av
        from core.telegram.media import describe_image

        encoder: Any = av.CodecContext.create("png", "w")
        encoder.width = 2
        encoder.height = 2
        encoder.pix_fmt = "rgb24"
        frame: Any = av.VideoFrame(2, 2, "rgb24")
        data: bytes = b"".join(
            bytes(packet) for packet in encoder.encode(frame)
        )
        client: Any = SimpleNamespace(
            responses=SimpleNamespace(
                create=AsyncMock(
                    return_value=SimpleNamespace(output_text="A sticker")
                )
            )
        )
        context: Any = AsyncMock()
        context.__aenter__.return_value = client

        with patch("openai.AsyncOpenAI", return_value=context):
            self.assertEqual(await describe_image(data), "A sticker")
        request: Any = client.responses.create.call_args.kwargs
        self.assertTrue(
            request["input"][0]["content"][1]["image_url"].startswith(
                "data:image/png;base64,"
            )
        )

    async def test_image_failure_preserves_caption(self) -> None:
        self.service.bot.image = AsyncMock(
            side_effect=RuntimeError("unavailable")
        )
        payload: dict[str, Any] = {
            **self.message(),
            "photo": [{"file_id": "photo"}],
        }
        result: str = await self.service.format_message("bot", payload)
        self.assertIn("Привіт", result)
        self.assertIn("could not be viewed", result)

    async def test_account_wrong_identity_never_becomes_ready(self) -> None:
        self.config.session_path.touch()
        client: Any = SimpleNamespace(
            add_event_handler=Mock(),
            connect=AsyncMock(),
            is_user_authorized=AsyncMock(return_value=True),
            get_me=AsyncMock(return_value=SimpleNamespace(id=99, bot=False)),
            disconnect=AsyncMock(),
        )

        with patch("telethon.TelegramClient", return_value=client):
            await self.service.account.run()
        self.assertFalse(self.service.account.ready)
        client.disconnect.assert_awaited()

    async def test_blank_configuration_disables_network(self) -> None:
        with (
            patch.dict("os.environ", {}, clear=True),
            patch("core.telegram.service.TelegramService") as service,
        ):
            await telegram_worker()
            service.assert_not_called()

    def test_empty_env_values_use_defaults(self) -> None:
        with patch.dict(
            "os.environ",
            {
                "TELEGRAM_OWNER_ID": "",
                "TELEGRAM_API_ID": "",
                "TELEGRAM_STATE_DIR": "",
                "TELEGRAM_ACCOUNT_ENABLED": "",
                "TELEGRAM_ACCOUNT_CHAT_IDS": "",
            },
            clear=True,
        ):
            config: TelegramConfig = TelegramConfig.from_env()

        self.assertFalse(config.bot_enabled)
        self.assertFalse(config.account_enabled)
        self.assertEqual(
            config.directory, Path.home() / ".local/share/senko/telegram"
        )

    async def test_tools_register_and_route_to_separate_transports(
        self,
    ) -> None:
        package: ModuleType = ModuleType("tools")
        package.__path__ = [
            str(Path(__file__).resolve().parents[1] / "core/src/tools")
        ]
        with patch.dict("sys.modules", {"tools": package}):
            module: Any = importlib.import_module("tools.telegram")

        bot: Any = SimpleNamespace(send=AsyncMock(return_value=[1]))
        account: Any = SimpleNamespace(
            send=AsyncMock(return_value=2),
            mark_read=AsyncMock(),
            list_chats=AsyncMock(return_value={"chats": []}),
            image=AsyncMock(return_value=None),
            get_history=AsyncMock(return_value={"messages": []}),
        )

        with patch.object(
            TelegramService,
            "current",
            SimpleNamespace(bot=bot, account=account),
        ):
            await module.TelegramBotTool.send_message("owner", None)
            await module.TelegramAccountTool.send_message(
                -100123, "as owner", 9
            )
            await module.TelegramAccountTool.mark_read(-100123, 9)
            await module.TelegramAccountTool.list_chats("alice", 0, 10)
            await module.TelegramAccountTool.view_image(-100123, 9)
            await module.TelegramAccountTool.get_history(-100123, 4, 10, None)

        bot.send.assert_awaited_once_with("owner", None)
        account.send.assert_awaited_once_with(-100123, "as owner", 9)
        account.mark_read.assert_awaited_once_with(-100123, 9)
        account.list_chats.assert_awaited_once_with("alice", 0, 10)
        account.image.assert_awaited_once_with(-100123, 9)
        account.get_history.assert_awaited_once_with(-100123, 4, 10, None)
        self.assertTrue(
            {
                "telegrambot_send_message",
                "telegramaccount_send_message",
                "telegramaccount_mark_read",
                "telegramaccount_get_history",
            }
            <= module.Tool.tools.keys()
        )

    async def test_mcp_rechecks_inbox_and_exceptions_before_wake(self) -> None:
        self.enterContext(
            patch("core.telegram.service.time", return_value=9999999999)
        )
        self.service.account.read_boundary = AsyncMock(return_value=0)
        self.enterContext(patch.object(Queues, "account", asyncio.Queue()))
        self.enterContext(patch.object(ModeState, "account_wake", False))
        self.enterContext(
            patch.dict(
                os.environ,
                SENKO_MCP_RULES=json.dumps(
                    {
                        "-100123": {
                            "ignore": True,
                            "senders": {"55": {"notify": True}},
                        }
                    }
                ),
            )
        )
        account: TelegramAccount = self.service.account
        account.ready = True

        for chat, sender in [
            (42, 55),
            (999, 55),
            (-100123, 42),
            (-100123, 999),
            (-100123, 72),
        ]:
            event: Any = self.account_event(chat)
            event.sender_id = sender
            event.message.id = sender

            await account.receive(event)
            self.service.inbox.add(
                "account",
                f"old-{chat}-{sender}",
                {"chat_id": chat, "owner_id": 42, "sender_id": sender},
            )

        self.assertEqual(ModeState.mode, RuntimeMode.SLEEP)
        await account.receive(self.account_event())
        await account.receive(self.account_event())
        task: asyncio.Task[None] = asyncio.create_task(self.service.deliver())

        await asyncio.sleep(0.01)
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        self.assertTrue(self.queue.empty())
        self.assertEqual(Queues.account.qsize(), 1)
        self.assertEqual(Queues.account.get_nowait().payload["sender_id"], 55)
        Queues.account.task_done()

    async def test_exhaustion_preserves_bot_and_does_not_replay_account(
        self,
    ) -> None:
        self.service.account.ready = True
        with patch.dict(os.environ, SENKO_MCP_DAILY_TOKENS="0"):
            await self.service.account.receive(self.account_event())
            self.assertFalse(self.service.inbox.pending())
            self.assertEqual(ModeState.mode, RuntimeMode.SLEEP)

            for _ in range(2):
                self.service.bot.receive(
                    {"update_id": 1, "message": self.message()}
                )
            task: asyncio.Task[None] = asyncio.create_task(
                self.service.deliver()
            )

            await asyncio.sleep(0.01)
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            self.assertEqual(self.queue.qsize(), 1)
            message: Any = self.queue.get_nowait()
            self.assertEqual(message.trace.source, "bot")
            message.acknowledge()
            self.queue.task_done()

        await self.service.account.receive(self.account_event())
        self.assertFalse(self.service.inbox.pending())

    async def test_mcp_skip_is_one_call_and_malformed_is_not_skip(
        self,
    ) -> None:
        from core import meter
        from core.telegram.triage import Delivery, assess

        delivery: Delivery = Delivery(
            {
                "message_id": 1,
                "chat_id": 77,
                "sender_id": 99,
                "text": "ordinary",
            },
            meter.Trace("account"),
            Mock(),
        )
        meter.current.set(delivery.trace)
        memory: Any = SimpleNamespace(
            root=Path(self.directory.name),
            search=AsyncMock(return_value=[{"text": "word " * 3000}]),
        )
        from core.telegram import notes

        notes.save_note(
            notes.paths(memory.root, 77, 1),
            "context",
            "Release coordination",
            "77/1",
        )
        delivery.payload["messages"] = [
            dict(delivery.payload, sent_at="10:00", sender_name="Alice"),
            dict(
                delivery.payload,
                message_id=2,
                sender_id=100,
                sent_at="10:01",
                sender_name="Bob",
            ),
        ]
        response: Any = SimpleNamespace(
            status="completed", output_text="0", output=[]
        )
        create: AsyncMock = AsyncMock(return_value=response)
        client: Any = SimpleNamespace(responses=SimpleNamespace(create=create))

        await assess(client, memory, delivery)
        create.assert_awaited_once()
        self.assertNotIn("tools", create.call_args.kwargs)
        self.assertIn(
            notes.IMPORTANCE, create.call_args.kwargs["instructions"]
        )
        inputs: list[dict[str, str]] = create.call_args.kwargs["input"]
        self.assertEqual(len(inputs), 1)
        batch: dict[str, Any] = json.loads(
            inputs[0]["content"].split("\nReferences:")[0]
        )
        self.assertEqual(batch["messages"], delivery.payload["messages"])
        self.assertIn("Release coordination", batch["chat_notes"]["context"])
        self.assertLess(str(create.call_args.kwargs).count("word "), 513)
        response.status = "incomplete"

        with self.assertRaises(ValueError):
            await assess(client, memory, delivery)
        response.status = "completed"
        response.output_text = ""

        with self.assertRaises(ValueError):
            await assess(client, memory, delivery)

    async def test_isolated_assessment_limits_chat_and_delivers_one_notice(
        self,
    ) -> None:
        from core import meter
        from core.telegram.triage import Delivery, assess

        delivery: Delivery = Delivery(
            {
                "owner_id": 42,
                "message_id": 1,
                "chat_id": 77,
                "sender_id": 99,
                "text": "Decision?",
            },
            meter.Trace("account"),
            Mock(),
        )
        meter.activate(delivery.trace)
        memory: Any = SimpleNamespace(
            root=Path(self.directory.name), search=AsyncMock(return_value=[])
        )
        history: Any = SimpleNamespace(
            type="function_call",
            call_id="abc",
            name="telegramaccount_get_history",
            arguments='{"chat_id":77}',
        )
        decide: Any = SimpleNamespace(
            status="completed", output_text="1", output=[]
        )
        lookup: Any = SimpleNamespace(
            status="completed", output_text="", output=[history]
        )
        notice: Any = SimpleNamespace(
            status="completed", output_text="Потрібне рішення.", output=[]
        )
        create: AsyncMock = AsyncMock(side_effect=[decide, lookup, notice])
        client: Any = SimpleNamespace(responses=SimpleNamespace(create=create))
        tools: Any = SimpleNamespace(
            tools_shamas=[
                {"name": name}
                for name in (
                    "telegramaccount_get_history",
                    "telegramaccount_send_message",
                    "terminal_command",
                )
            ],
            execute=AsyncMock(return_value={"output": '{"success":true}'}),
        )
        self.enterContext(
            patch.dict("sys.modules", {"tools": SimpleNamespace(Tool=tools)})
        )
        self.enterContext(
            patch.object(TelegramService, "current", self.service)
        )
        send: AsyncMock = self.enterContext(
            patch.object(self.service.bot, "send", new_callable=AsyncMock)
        )

        await assess(client, memory, delivery)
        tools.execute.assert_awaited_once_with(history)
        send.assert_awaited_once_with("Потрібне рішення.", None)
        self.assertEqual(
            {schema["name"] for schema in create.call_args.kwargs["tools"]},
            {"telegramaccount_get_history", "search_memory", "save_note"},
        )

        with meter.database() as db:
            self.assertEqual(
                db.execute(
                    "SELECT count(*),count(DISTINCT event) FROM calls WHERE source='account'"
                ).fetchone(),
                (3, 1),
            )

        for name, chat in (
            ("telegramaccount_get_history", 78),
            ("telegramaccount_send_message", 77),
        ):
            history.arguments = json.dumps({"chat_id": chat})
            history.name = name
            create.side_effect = [decide, lookup]

            with self.assertRaises(ValueError):
                await assess(client, memory, delivery)

        self.assertEqual(tools.execute.await_count, 1)
        self.assertEqual(send.await_count, 1)

    def test_conflicting_claim_does_not_consume_a_new_message(self) -> None:
        first: dict[str, int] = {
            "owner_id": 42,
            "chat_id": 77,
            "message_id": 1,
        }
        second: dict[str, int] = dict(first, message_id=2)
        inbox: TelegramInbox = self.service.inbox
        self.assertTrue(inbox.claim([first], "notice"))
        self.assertFalse(inbox.claim([second, first], "notice"))
        self.assertFalse(inbox.claim([first, second], "notice"))
        self.assertEqual(inbox.outcome(first, "notice"), (None,))
        self.assertIsNone(inbox.outcome(second, "notice"))
        self.assertTrue(inbox.claim([second], "notice"))

    async def test_unconfirmed_api_notice_is_not_replayed_after_reopening_inbox(
        self,
    ) -> None:
        from core import meter
        from core.telegram.triage import Delivery

        first: dict[str, int] = {
            "owner_id": 42,
            "chat_id": 77,
            "message_id": 1,
        }
        rows: list[dict[str, int]] = [first, dict(first, message_id=2)]
        delivery: Delivery = Delivery(
            dict(first, messages=rows), meter.Trace("account"), Mock()
        )
        self.enterContext(
            patch.object(TelegramService, "current", self.service)
        )
        send: AsyncMock = self.enterContext(
            patch.object(self.service.bot, "send", side_effect=TimeoutError)
        )

        with self.assertRaises(TimeoutError):
            await delivery.notify(rows, "Потрібне рішення.")
        self.assertTrue(delivery.acted)
        recovered: TelegramInbox = TelegramInbox(
            self.config.directory / "inbox.sqlite3"
        )
        self.addCleanup(recovered.close)

        with patch.object(self.service, "inbox", recovered):
            await delivery.notify(rows, "Потрібне рішення.")
        self.assertEqual(
            [recovered.outcome(row, "notice") for row in rows],
            [(None,), (None,)],
        )
        send.assert_awaited_once()

    async def test_interrupted_api_reply_cannot_repeat_an_external_action(
        self,
    ) -> None:
        from core import meter
        from core.telegram.triage import Delivery, assess

        row: dict[str, Any] = {
            "owner_id": 42,
            "chat_id": 77,
            "message_id": 1,
            "sender_id": 99,
            "text": "Confirm?",
        }
        delivery: Delivery = Delivery(
            dict(row, messages=[row, dict(row, message_id=2)]),
            meter.Trace("account"),
            Mock(),
        )
        meter.activate(delivery.trace)
        memory: Any = SimpleNamespace(
            root=Path(self.directory.name), search=AsyncMock(return_value=[])
        )
        history: Any = SimpleNamespace(
            type="function_call",
            call_id="abc",
            name="telegramaccount_get_history",
            arguments='{"chat_id":77}',
        )
        reply: Any = SimpleNamespace(
            type="function_call",
            call_id="def",
            name="telegramaccount_send_message",
            arguments='{"chat_id":77,"text":"ok"}',
        )
        create: AsyncMock = AsyncMock(
            return_value=SimpleNamespace(
                status="completed", output=[history, reply]
            )
        )
        client: Any = SimpleNamespace(responses=SimpleNamespace(create=create))
        success: dict[str, str] = {"output": '{"success":true}'}
        tools: Any = SimpleNamespace(
            tools_shamas=[],
            execute=AsyncMock(side_effect=[success, TimeoutError, success]),
        )
        self.enterContext(
            patch.dict("sys.modules", {"tools": SimpleNamespace(Tool=tools)})
        )
        self.enterContext(
            patch.object(TelegramService, "current", self.service)
        )
        self.enterContext(
            patch.dict(
                os.environ,
                SENKO_HYBRID="0",
                SENKO_MCP_RULES='{"77":{"reply":"confirm"}}',
            )
        )

        with self.assertRaises(TimeoutError):
            await assess(client, memory, delivery)
        self.assertTrue(delivery.acted)
        self.assertEqual(self.service.inbox.outcome(row, "reply"), (None,))
        self.assertEqual(
            self.service.inbox.outcome(dict(row, message_id=2), "reply"),
            (None,),
        )

        with self.assertRaisesRegex(ValueError, "prior Telegram reply"):
            await assess(client, memory, delivery)
        self.assertEqual(
            [entry.args[0] for entry in tools.execute.await_args_list],
            [history, reply, history],
        )


if __name__ == "__main__":
    unittest.main()
