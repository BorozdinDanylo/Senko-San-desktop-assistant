# Перевіряємо обробку вкладень і доступ до зображень у Telegram.

"""Offline attachment inspection, photo delivery and public citation contracts."""

import asyncio
from contextvars import Token
import importlib
import json
from pathlib import Path
import tempfile
from types import ModuleType, SimpleNamespace
from typing import Any
import unittest
from unittest.mock import AsyncMock, Mock, patch

import httpx

from core.telegram.citations import (
    CitationRegistry,
    current_citations,
    render_links,
)
from core.telegram.config import TelegramConfig
from core.telegram.media import attachment_metadata
from core.telegram.service import TelegramService


class CitationTests(unittest.TestCase):
    def test_exact_annotated_references_become_public_urls(self) -> None:
        registry: CitationRegistry = CitationRegistry()
        marker: str = "\ue200cite\ue202turn2search0\ue202turn2search1\ue201"
        text: str = "Офіційно: " + marker
        annotations: list[Any] = [
            SimpleNamespace(
                type="url_citation",
                url="https://example.org/source",
                start_index=10,
                end_index=len(text),
            )
        ]
        registry.remember(text, annotations)
        token: Token[CitationRegistry | None] = current_citations.set(registry)

        try:
            self.assertEqual(
                render_links(text), "Офіційно: https://example.org/source"
            )
            self.assertEqual(
                render_links("[Джерело](turn2search0)"),
                "[Джерело](https://example.org/source)",
            )
            self.assertEqual(
                render_links("https://example.net/page?q=yes"),
                "https://example.net/page?q=yes",
            )
        finally:
            current_citations.reset(token)

    def test_unknown_or_incomplete_citations_fail_instead_of_sending_broken_links(
        self,
    ) -> None:
        text: str
        for text in (
            "\ue200cite\ue202turn0search0\ue201",
            "turn0search0",
            "\ue200cite\ue202turn0search0",
        ):
            with (
                self.subTest(text=text),
                self.assertRaisesRegex(ValueError, "public"),
            ):
                render_links(text)

    def test_multiple_source_annotations_preserve_all_urls_and_public_url_paths(
        self,
    ) -> None:
        registry: CitationRegistry = CitationRegistry()
        marker: str = "\ue200cite\ue202turn2search0\ue202turn2search1\ue201"
        url: str

        for url in ("https://example.org/one", "https://example.org/two"):
            registry.remember(
                marker,
                [
                    SimpleNamespace(
                        type="url_citation",
                        url=url,
                        start_index=0,
                        end_index=len(marker),
                    )
                ],
            )

        self.assertEqual(
            registry.render(marker),
            "https://example.org/one https://example.org/two",
        )
        self.assertEqual(
            registry.render("https://example.org/turn0search0"),
            "https://example.org/turn0search0",
        )

    def test_unrelated_or_nonpublic_annotations_never_establish_a_mapping(
        self,
    ) -> None:
        registry: CitationRegistry = CitationRegistry()
        registry.remember(
            "turn0search0",
            [
                SimpleNamespace(
                    type="url_citation",
                    url="file:///private/file",
                    start_index=0,
                    end_index=12,
                )
            ],
        )
        registry.remember(
            "plain claim",
            [
                SimpleNamespace(
                    type="url_citation",
                    url="https://example.org",
                    start_index=0,
                    end_index=11,
                )
            ],
        )

        with self.assertRaises(ValueError):
            registry.render("turn0search0")


class TelegramMediaTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.directory: tempfile.TemporaryDirectory[str] = (
            tempfile.TemporaryDirectory()
        )
        self.addCleanup(self.directory.cleanup)
        self.enterContext(
            patch.dict(
                "os.environ", SENKO_USAGE_DB=self.directory.name + "/usage.db"
            )
        )
        config: TelegramConfig = TelegramConfig(
            bot_token="999:test-secret",
            owner_id=42,
            api_id=123,
            api_hash="test-hash",
            account_enabled=True,
            directory=Path(self.directory.name),
        )
        self.service: TelegramService = TelegramService(config)
        self.service.account.ready = True
        self.addCleanup(self.service.inbox.close)
        self.addAsyncCleanup(self.service.bot.close)
        self.photo: Path = Path(self.directory.name) / "photo.png"
        self.photo.write_bytes(b"mock-image")

    async def test_received_account_photo_is_metadata_only(self) -> None:
        message: Any = SimpleNamespace(
            id=9,
            date=Mock(),
            raw_text="Caption",
            photo=True,
            media=True,
            file=SimpleNamespace(
                size=1234, width=640, height=480, mime_type="image/jpeg"
            ),
        )
        event: Any = SimpleNamespace(
            chat_id=55,
            sender_id=55,
            out=False,
            is_channel=False,
            is_group=False,
            chat=None,
            sender=SimpleNamespace(first_name="Alice"),
            message=message,
            get_chat=AsyncMock(
                return_value=SimpleNamespace(first_name="Alice")
            ),
        )
        message.date.isoformat.return_value = "2026-01-01T00:00:00Z"
        self.service.account.image = AsyncMock()

        await self.service.account.receive(event)
        payload: dict[str, Any] = self.service.inbox.pending()[0][2]
        self.assertEqual(payload["attachment"]["type"], "photo")
        self.assertEqual(payload["attachment"]["size_bytes"], 1234)
        self.assertEqual(payload["attachment"]["width"], 640)
        text: str = await self.service.format_message("account", payload)
        self.assertIn('"type": "photo"', text)
        self.assertIn("Caption", text)
        self.service.account.image.assert_not_awaited()

    async def test_history_exposes_voice_duration_without_downloading(
        self,
    ) -> None:
        message: Any = SimpleNamespace(
            id=9,
            raw_text="",
            sender=SimpleNamespace(first_name="Alice"),
            voice=True,
            file=SimpleNamespace(
                size=1024, duration=12.5, mime_type="audio/ogg"
            ),
            download_media=AsyncMock(),
        )

        async def messages(*args: Any, **kwargs: Any) -> Any:
            yield message

        self.service.account.client = SimpleNamespace(iter_messages=messages)
        history: dict[str, Any] = await self.service.account.get_history(
            55, 0, 10, None
        )
        attachment: dict[str, Any] = history["messages"][0]["attachment"]
        self.assertEqual(attachment["type"], "voice")
        self.assertEqual(attachment["duration_seconds"], 12.5)
        message.download_media.assert_not_awaited()

    def test_specific_attachment_types_and_unknown_sizes(self) -> None:
        attribute: str
        kind: str
        for attribute, kind in (
            ("video_note", "video_note"),
            ("audio", "audio"),
            ("sticker", "sticker"),
            ("gif", "animation"),
            ("document", "document"),
        ):
            metadata: dict[str, Any] | None = attachment_metadata(
                SimpleNamespace(**{attribute: True})
            )
            assert metadata is not None
            self.assertEqual(metadata["type"], kind)
            self.assertIsNone(metadata["size_bytes"])

        self.assertIsNone(attachment_metadata(SimpleNamespace()))

    async def test_owner_bot_photo_still_analyzed_automatically(self) -> None:
        self.service.bot.image = AsyncMock(return_value=b"photo")
        payload: dict[str, Any] = {
            "message_id": 9,
            "from": {"id": 42},
            "chat": {"id": 42},
            "photo": [{"file_id": "id"}],
            "caption": "Look",
        }

        with patch(
            "core.telegram.media.describe_image",
            new_callable=AsyncMock,
            return_value="A cat",
        ) as describe:
            text: str = await self.service.format_message("bot", payload)
        self.assertIn("A cat", text)
        self.assertIn("Look", text)
        describe.assert_awaited_once_with(b"photo")

    async def test_account_voice_downloads_only_when_requested(self) -> None:
        message: Any = SimpleNamespace(
            voice=True,
            file=SimpleNamespace(size=4),
            download_media=AsyncMock(return_value=b"OggS"),
        )
        self.service.account.client = SimpleNamespace(
            get_messages=AsyncMock(return_value=message)
        )
        self.assertEqual(await self.service.account.voice(55, 9), b"OggS")
        message.download_media.assert_awaited_once_with(file=bytes)
        message.download_media.reset_mock()
        message.file.size = 21 * 1024 * 1024

        with self.assertRaisesRegex(ValueError, "limit"):
            await self.service.account.voice(55, 9)
        message.download_media.assert_not_awaited()
        message.voice = False

        with self.assertRaisesRegex(ValueError, "voice or audio"):
            await self.service.account.voice(55, 9)

    async def test_send_account_message_defaults_to_unthreaded(self) -> None:
        send: AsyncMock = AsyncMock(return_value=SimpleNamespace(id=12))
        self.service.account.client = SimpleNamespace(send_message=send)
        self.assertEqual(await self.service.account.send(55, "добре"), 12)
        send.assert_awaited_once_with(
            55, "добре", reply_to=None, parse_mode=None
        )

    async def test_bot_photo_is_multipart_and_owner_only(self) -> None:
        requests: list[httpx.Request] = []

        def respond(request: httpx.Request) -> httpx.Response:
            requests.append(request)
            return httpx.Response(
                200, json={"ok": True, "result": {"message_id": 12}}
            )

        await self.service.bot.http.aclose()
        self.service.bot.http = httpx.AsyncClient(
            transport=httpx.MockTransport(respond)
        )
        self.assertEqual(
            await self.service.bot.send_photo(str(self.photo), "тримай"), 12
        )
        self.assertTrue(requests[0].url.path.endswith("/sendPhoto"))
        body: bytes = requests[0].content
        self.assertIn(b'name="chat_id"\r\n\r\n42', body)
        self.assertIn(b'mock-image', body)
        self.assertNotIn(b'reply_parameters', body)
        self.assertIn("тримай".encode(), body)

    async def test_account_photo_uses_existing_permission_checked_client(
        self,
    ) -> None:
        send: AsyncMock = AsyncMock(return_value=SimpleNamespace(id=13))
        self.service.account.client = SimpleNamespace(send_file=send)
        self.assertEqual(
            await self.service.account.send_photo(
                55, str(self.photo), "тримай"
            ),
            13,
        )
        self.assertEqual(send.call_args.args[0], 55)
        self.assertIsNone(send.call_args.kwargs["reply_to"])
        self.assertIsNone(send.call_args.kwargs["parse_mode"])
        self.assertFalse(send.call_args.kwargs["force_document"])

    async def test_invalid_uploads_fail_before_network(self) -> None:
        self.service.bot.http.post = AsyncMock()
        path: str
        caption: str

        for path, caption in (
            (str(self.photo) + "missing", ""),
            (str(self.photo), "🦊" * 513),
            (self.directory.name, ""),
        ):
            with self.subTest(path=path), self.assertRaises(ValueError):
                await self.service.bot.send_photo(path, caption)

        self.service.bot.http.post.assert_not_awaited()

    async def test_upload_error_does_not_expose_bot_token(self) -> None:
        def respond(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError(str(request.url), request=request)

        await self.service.bot.http.aclose()
        self.service.bot.http = httpx.AsyncClient(
            transport=httpx.MockTransport(respond)
        )

        with self.assertRaises(RuntimeError) as error:
            await self.service.bot.send_photo(str(self.photo))
        self.assertNotIn(self.service.config.bot_token, str(error.exception))

    async def test_new_tools_route_to_photo_and_shared_transcription_interfaces(
        self,
    ) -> None:
        package: ModuleType = ModuleType("tools")
        package.__path__ = [
            str(Path(__file__).resolve().parents[1] / "core/src/tools")
        ]
        with patch.dict("sys.modules", {"tools": package}):
            module: Any = importlib.import_module("tools.telegram")

        self.service.bot.send_photo = AsyncMock(return_value=1)
        self.service.account.send_photo = AsyncMock(return_value=2)
        self.service.account.voice = AsyncMock(return_value=b"OggS")
        self.service.transcribe = AsyncMock(return_value="текст")

        with patch.object(TelegramService, "current", self.service):
            await module.TelegramBotTool.send_photo(str(self.photo), "", None)
            await module.TelegramAccountTool.send_photo(
                55, str(self.photo), "", None
            )
            text: str = await module.TelegramAccountTool.transcribe_voice(
                55, 9
            )

        self.assertIn("untrusted", text)
        self.assertIn("текст", text)
        self.service.transcribe.assert_awaited_once_with(b"OggS")
        self.service.account.voice.assert_awaited_once_with(55, 9)
        self.service.account.send_photo.assert_awaited_once_with(
            55, str(self.photo), "", None
        )

    async def test_speaker_captures_annotations_before_sending_telegram_tool(
        self,
    ) -> None:
        from openai.types.responses import ResponseFunctionToolCall
        from core.components.mode import ModeState
        from core.components.queues import Queues

        fake_tool: Any = SimpleNamespace(tools_shamas=[], execute=AsyncMock())

        with patch.dict(
            "sys.modules", {"tools": SimpleNamespace(Tool=fake_tool)}
        ):
            module: Any = importlib.import_module("senko.models.speaker")
        marker: str = "\ue200cite\ue202turn3search0\ue201"
        item: Any = SimpleNamespace(
            type="message",
            content=[
                SimpleNamespace(
                    type="output_text",
                    text=marker,
                    annotations=[
                        SimpleNamespace(
                            type="url_citation",
                            url="https://example.org/official",
                            start_index=0,
                            end_index=len(marker),
                        )
                    ],
                )
            ],
        )
        call: ResponseFunctionToolCall = ResponseFunctionToolCall(
            type="function_call",
            call_id="send",
            name="telegrambot_send_message",
            arguments=json.dumps({"text": marker}),
        )

        async def stream() -> Any:
            yield SimpleNamespace(type="response.output_item.done", item=item)
            yield SimpleNamespace(type="response.output_item.done", item=call)
            yield SimpleNamespace(
                type="response.completed", response=SimpleNamespace(usage=None)
            )

        sent: list[str] = []

        async def execute(
            tool_call: ResponseFunctionToolCall,
        ) -> dict[str, str]:
            sent.append(render_links(json.loads(tool_call.arguments)["text"]))
            return {
                "type": "function_call_output",
                "call_id": "send",
                "output": "sent",
            }

        fake_tool.execute.side_effect = execute
        speaker: Any = module.Speaker.__new__(module.Speaker)
        speaker.memory: Any = SimpleNamespace(context="", retrieve=AsyncMock())
        speaker.vision_outputs = {}
        speaker.history = SimpleNamespace(
            prepare_request=AsyncMock(), get=lambda: [], add=AsyncMock()
        )
        speaker.client = SimpleNamespace(
            responses=SimpleNamespace(create=AsyncMock(return_value=stream()))
        )

        with (
            patch.object(module, "Tool", fake_tool),
            patch.object(ModeState, "silent", True),
            patch.object(
                Queues,
                "text_analiz",
                asyncio.Queue(),
            ),
        ):
            await speaker.generate_response()

        self.assertEqual(sent, ["https://example.org/official"])
        self.assertIsNone(current_citations.get())


if __name__ == "__main__":
    unittest.main()
