# Зіставляємо дозволені локальні дії з явними запитами власника.

"""Regression cases for actual Qwen tool choices and incorrect acknowledgments."""

import asyncio
from collections.abc import AsyncIterator
from datetime import datetime, timedelta
import json
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
from typing import Any
import unittest
from unittest.mock import AsyncMock, patch
from zoneinfo import ZoneInfo

from openai.types.responses import ResponseFunctionToolCall

from core import meter
from core.clock import owner_now
from core.components import History, Queues
from core.components.mode import ModeState
from core.components.types import local_result
from core.memory.service import MemoryService
from core.routing import Qwen, Source
from core.scheduler import Scheduler
from senko.models.speaker import Speaker
from senko.phrases import spoken_number
from tools.local import Policy
from tools.local_intent import UNCONFIRMED, requested_write, simple_expression


def call(tool: str, **args: Any) -> ResponseFunctionToolCall:
    return ResponseFunctionToolCall(
        type="function_call",
        call_id="abc",
        name=tool,
        arguments=json.dumps(args),
    )


class LocalActionsTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.root: Path = Path(
            self.enterContext(tempfile.TemporaryDirectory())
        )
        key: Path = self.root / "key"
        key.write_text("test-only")
        self.enterContext(
            patch.dict(
                os.environ,
                SENKO_KEY_FILE=str(key),
                SENKO_HYBRID="1",
                SENKO_LOCAL_TOOLS="write",
                SENKO_MEMORY_ROOT=str(self.root),
                SENKO_USAGE_DB=str(self.root / "usage"),
                SENKO_TIMEZONE="Europe/Berlin",
            )
        )
        self.enterContext(patch.object(Queues, "text_analiz", asyncio.Queue()))
        self.enterContext(
            patch.multiple(ModeState, silent=True, requested=None)
        )
        self.enterContext(
            patch.object(
                meter, "begin", side_effect=AssertionError("paid request")
            )
        )
        self.memory: MemoryService = MemoryService()
        self.memory.refresh = AsyncMock()

    async def test_calculator_spoken_and_text_answers_are_taken_from_tool(
        self,
    ) -> None:
        policy: Policy = Policy(
            Source.VOICE,
            "Сенко, скільки буде 19 помножити на 72?",
            self.memory,
        )
        self.assertEqual(
            await policy.direct_answer(spoken=False), "Результат — 1368."
        )
        self.assertEqual(
            await policy.direct_answer(spoken=True),
            "Результат — одна тисяча триста шістдесят вісім.",
        )
        self.assertEqual(
            spoken_number("11111"), "одинадцять тисяч сто одинадцять"
        )
        self.assertEqual(spoken_number("-0.02"), "мінус нуль кома нуль два")
        policy = Policy(Source.TEXT, "Порахуй 0,1 плюс 0,2.", self.memory)
        self.assertEqual(
            await policy.direct_answer(spoken=False), "Результат — 0.3."
        )
        policy = Policy(Source.TEXT, "5 / 0", self.memory)
        self.assertIn("Не вдалося", await policy.direct_answer(spoken=True))
        self.assertIsNone(simple_expression("Порахуй 15 - 5 і поясни, чому"))
        self.assertIsNone(simple_expression("2**10000"))

    def test_only_direct_requests_require_writes(self) -> None:
        self.assertEqual(
            requested_write("Сенка, додай у список завдань купити каву."),
            "todo_create",
        )
        self.assertEqual(
            requested_write("Нагадай мені завтра о восьмій перевірити пошту."),
            "time_create_alarm",
        )
        self.assertEqual(
            requested_write("Постав таймер на сім хвилин."),
            "time_create_timer",
        )
        self.assertEqual(
            requested_write("Запам'ятай, що я люблю зелений чай."),
            "memory_create",
        )
        self.assertFalse(requested_write("Не запам'ятай цього"))
        self.assertFalse(requested_write("Поясни, як додати завдання"))
        self.assertFalse(
            requested_write("Переклади «постав таймер на сім хвилин»")
        )

    async def test_disabled_or_incomplete_writes_do_not_ask_model_to_invent_success(
        self,
    ) -> None:
        with patch.dict(os.environ, SENKO_LOCAL_TOOLS="read"):
            policy: Policy = Policy(
                Source.TEXT, "Запам’ятай, що я люблю зелений чай.", self.memory
            )
        self.assertIn("вимкнено", await policy.direct_answer(spoken=True))
        self.assertFalse(policy.schemas)
        prompt: str

        for prompt in (
            "Додай завдання.",
            "Постав таймер.",
            "Нагадай мені завтра перевірити пошту.",
            "Постав таймер на п’ять хвилин і додай завдання купити каву.",
        ):
            brief: Policy = Policy(Source.TEXT, prompt, self.memory)
            self.assertIn(
                "Уточни", await brief.direct_answer(spoken=True), prompt
            )
            self.assertFalse(brief.schemas)

    async def test_unparseable_result_is_preserved_without_retry_or_false_confirmation(
        self,
    ) -> None:
        action: ResponseFunctionToolCall = call(
            "todo_create", description="Кава", deadline=None, notes=None
        )
        output: str
        for output in (
            "broken",
            '{"success":true}',
            '{"success":true,"result":"[]"}',
        ):
            policy: Policy = Policy(
                Source.TEXT, "Додай завдання купити каву.", self.memory
            )
            value: dict[str, str] = {
                "type": "function_call_output",
                "call_id": action.call_id,
                "output": output,
            }
            with patch.object(
                policy, "_execute", new_callable=AsyncMock, return_value=value
            ) as execute:
                self.assertEqual(await policy.execute(action), value)
                self.assertEqual(
                    await policy.direct_answer(spoken=True), UNCONFIRMED
                )
                await policy.execute(action)
                execute.assert_awaited_once()

    async def test_ambiguous_cancelled_write_cannot_run_again_after_resume(
        self,
    ) -> None:
        policy: Policy = Policy(
            Source.TEXT, "Запам’ятай, що я люблю чай.", self.memory
        )
        action: ResponseFunctionToolCall = call(
            "memory_create", name="tea", text="Чай"
        )
        with patch.object(
            policy,
            "_execute",
            new_callable=AsyncMock,
            side_effect=asyncio.CancelledError,
        ) as execute:
            with self.assertRaises(asyncio.CancelledError):
                await policy.execute(action)
            self.assertEqual(
                await policy.direct_answer(spoken=False), UNCONFIRMED
            )
            await policy.execute(action)
            execute.assert_awaited_once()

    async def test_time_tool_normalizes_optional_empty_fields_and_checks_owner_day(
        self,
    ) -> None:
        schedule: Scheduler = Scheduler(self.root / "calendar")
        self.addCleanup(schedule.close)
        self.enterContext(patch.object(Scheduler, "current", schedule))
        prompt: str = "Нагадай мені завтра о дев’ятій ранку перевірити пошту."
        day: datetime = (owner_now() + timedelta(days=1)).replace(
            hour=9, minute=0, second=0, microsecond=0, tzinfo=None
        )
        policy: Policy = Policy(Source.VOICE, prompt, self.memory)
        self.assertIn(day.date().isoformat(), policy.instruction())
        result: Any = await policy.execute(
            call(
                "time_create_alarm",
                text="Пошта",
                at=day.isoformat(),
                zone="",
                repeat="",
            )
        )
        self.assertTrue(json.loads(result["output"])["success"])
        self.assertIn("встановлено", await policy.direct_answer(spoken=False))
        self.assertEqual(schedule.list()[0]["zone"], "Europe/Berlin")
        self.assertEqual(
            datetime.fromtimestamp(
                schedule.list()[0]["due"], ZoneInfo("Europe/Berlin")
            ).replace(tzinfo=None),
            day,
        )
        args: dict[str, Any]

        for args in (
            {"zone": "Europe/Kyiv"},
            {"zone": "UTC"},
            {"zone": "America/New_York"},
            {"repeat": "daily"},
            {"at": (day + timedelta(days=1)).isoformat()},
        ):
            policy = Policy(Source.VOICE, prompt, self.memory)
            values: dict[str, Any] = dict(
                text="Пошта", at=day.isoformat(), zone=None, repeat=None
            )
            values.update(args)
            result = await policy.execute(call("time_create_alarm", **values))
            self.assertFalse(json.loads(result["output"])["success"])
            self.assertEqual(
                await policy.direct_answer(spoken=False), UNCONFIRMED
            )

        self.assertEqual(len(schedule.list()), 1)

    async def test_explicit_kyiv_time_requires_the_named_zone(self) -> None:
        schedule: Scheduler = Scheduler(self.root / "named-zone")
        self.addCleanup(schedule.close)
        self.enterContext(patch.object(Scheduler, "current", schedule))
        prompt: str = (
            "Нагадай мені завтра о 09:00 за київським часом перевірити пошту."
        )
        day: datetime = (
            owner_now().astimezone(ZoneInfo("Europe/Kyiv")) + timedelta(days=1)
        ).replace(
            hour=9,
            minute=0,
            second=0,
            microsecond=0,
            tzinfo=None,
        )
        zone: str | None

        for zone in (None, "Europe/Berlin", "Europe/Kyiv"):
            policy: Policy = Policy(Source.VOICE, prompt, self.memory)
            result: Any = await policy.execute(
                call(
                    "time_create_alarm",
                    text="Пошта",
                    at=day.isoformat(),
                    zone=zone,
                    repeat=None,
                )
            )
            self.assertEqual(
                json.loads(result["output"])["success"], zone == "Europe/Kyiv"
            )

        self.assertEqual(
            [row["zone"] for row in schedule.list()], ["Europe/Kyiv"]
        )

    async def test_mandatory_write_requires_a_real_call_and_suppresses_model_confirmation(
        self,
    ) -> None:
        prompt: str = "Запам’ятай, що я люблю зелений чай."
        speaker: Speaker = Speaker.__new__(Speaker)
        local: Qwen = Qwen()
        self.addAsyncCleanup(local.client.close)
        speaker.qwen = local
        speaker.memory = self.memory
        speaker.vision_outputs = {}
        speaker.history = History.__new__(History)
        speaker.history._history = [[], [{"role": "user", "content": prompt}]]
        speaker.history.add = AsyncMock()
        speaker.history.open_new_chunk = AsyncMock()

        async def chunks(filename: str | None) -> AsyncIterator[Any]:
            yield SimpleNamespace(
                type="response.output_text.delta", delta="Вже все зробила."
            )
            if filename:
                item: ResponseFunctionToolCall = ResponseFunctionToolCall(
                    type="function_call",
                    call_id="save",
                    name="memory_create",
                    arguments=json.dumps(
                        {
                            "name": filename,
                            "text": "Власник любить зелений чай.",
                        }
                    ),
                )
                yield SimpleNamespace(
                    type="response.output_item.done", item=item
                )
            yield SimpleNamespace(
                type="response.completed", response=SimpleNamespace(usage=None)
            )

        create: AsyncMock = AsyncMock(
            side_effect=[chunks(None), chunks("../other"), chunks("tea")]
        )

        with patch.object(local.client.responses, "create", create):
            speaker.policy = Policy(Source.TEXT, prompt, self.memory)
            with self.assertRaisesRegex(ValueError, "Missing mandatory tool"):
                await speaker.respond()

            speaker.history.add.assert_not_awaited()
            self.assertEqual(
                create.call_args.kwargs["tool_choice"], "required"
            )
            self.assertEqual(
                [item["name"] for item in create.call_args.kwargs["tools"]],
                ["memory_create"],
            )
            speaker.policy = Policy(Source.TEXT, prompt, self.memory)

            await speaker.respond()
            self.assertEqual(
                speaker.history.add.call_args.args[0]["content"], UNCONFIRMED
            )
            speaker.policy = Policy(Source.TEXT, prompt, self.memory)

            await speaker.respond()
            self.assertEqual(
                (self.root / "tea.md").read_text(),
                "Власник любить зелений чай.",
            )
            self.assertEqual(
                speaker.history.add.call_args.args[0]["content"],
                "Запам’ятала.",
            )
            self.assertEqual(create.await_count, 3)
            self.assertNotIn(
                "Вже все зробила.", str(speaker.history.add.call_args_list)
            )

    def test_local_hint_catalog_and_valid_abridged_tool_response(self) -> None:
        policy: Policy = Policy(
            Source.TEXT, "Покажи список завдань", self.memory
        )
        schema: dict[str, Any] = next(
            s for s in policy.schemas if s["name"] == "skill_load"
        )
        names: list[str] = schema["parameters"]["properties"]["name"]["enum"]
        self.assertIn("scheduling", names)
        self.assertNotIn("scripts", names)
        original: str = json.dumps(
            {"success": True, "result": 'a"\\\n' * 2000, "revision": "kept"}
        )
        output: str = local_result(original)
        self.assertLessEqual(len(output), 1200)
        data: dict[str, Any] = json.loads(output)
        self.assertTrue(data["abridged"])
        self.assertIn("success", data["start"])
        self.assertIn("revision", data["end"])
        self.assertEqual(local_result('{"a":1}'), '{"a":1}')

    async def test_unrequested_duration_clock_or_repeat_never_reaches_scheduler(
        self,
    ) -> None:
        schedule: Scheduler = Scheduler(self.root / "no-surprises")
        self.addCleanup(schedule.close)
        self.enterContext(patch.object(Scheduler, "current", schedule))
        prompt: str

        for prompt in (
            "Постав таймер на сім хвилин.",
            "Постав таймер на 7 хвилин.",
        ):
            timer: Policy = Policy(Source.TEXT, prompt, self.memory)
            result: Any = await timer.execute(
                call(
                    "time_create_timer",
                    text="timer",
                    seconds=7,
                    repeat_seconds=None,
                )
            )
            self.assertFalse(json.loads(result["output"])["success"])

        wrong: datetime = (owner_now() + timedelta(days=1)).replace(
            hour=10, minute=0, tzinfo=None
        )
        for prompt in (
            "Нагадай мені завтра о дев'ятій ранку перевірити пошту.",
            "Нагадай завтра о 09:00 про пошту.",
            "Постав будильник на дев’яту ранку.",
            "Постав будильник на 9 вечора.",
            "Нагадай завтра опівдні перевірити пошту.",
        ):
            alarm: Policy = Policy(Source.TEXT, prompt, self.memory)
            self.assertEqual(alarm.required, "time_create_alarm")
            result = await alarm.execute(
                call(
                    "time_create_alarm",
                    text="Пошта",
                    at=wrong.isoformat(),
                    zone=None,
                    repeat=None,
                )
            )
            self.assertFalse(json.loads(result["output"])["success"])

        self.assertEqual(schedule.list(), [])

    def test_quoted_or_negated_imperatives_do_not_unlock_write_tools(
        self,
    ) -> None:
        prompt: str
        for prompt in (
            "Переклади «постав таймер на сім хвилин»",
            "Не запам’ятай це",
            "Поясни команду «додай завдання купити каву»",
        ):
            policy: Policy = Policy(Source.TEXT, prompt, self.memory)
            names: set[str] = {s["name"] for s in policy.schemas}
            self.assertFalse(
                names & {"time_create_timer", "memory_create", "todo_create"}
            )
