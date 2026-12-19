from types import SimpleNamespace
import unittest
from unittest.mock import patch

from openai.types.responses import ResponseInputParam

from core.components.window import Window


class WindowTests(unittest.TestCase):
    def setUp(self) -> None:
        self.history: list[ResponseInputParam] = [[{"role": "developer", "content": "Rules"}],
            [{"role": "user", "content": "Project Neptune uses ticket 42"}],
            [{"type": "function_call", "name": "lookup", "call_id": "a", "arguments": "{}"}],
            [{"type": "function_call_output", "call_id": "a", "output": "verified"},
             {"role": "assistant", "content": "Neptune result"}]]
        self.history.extend([[{"role": "user", "content": "filler " * 480 + str(i)}] for i in range(50)])
        self.history.append([{"role": "user", "content": "Continue Neptune"}])

    def test_windows_preserve_active_task_rules_and_cross_chunk_tool_pairs(self) -> None:
        sizes: list[int] = []
        for limit in (4000, 8000, 16000):
            messages: ResponseInputParam
            count: int
            messages, count = Window().select(self.history, [], "", 0, 240000, recent=limit)
            sizes.append(count)
            self.assertEqual(messages[0]["role"], "developer")
            self.assertIn("ticket 42", str(messages))
            self.assertEqual([item.get("call_id") for item in messages if "call_id" in item], ["a", "a"])
            self.assertEqual(messages[-1]["content"], "Continue Neptune")
            self.assertLess(count, limit + 1500)
        self.assertTrue(sizes[0] < sizes[1] < sizes[2])
        self.assertEqual(len(self.history), 55)

    def test_reuses_blocks_and_grows_then_resets(self) -> None:
        window: Window = Window()
        schemas: list = []
        with patch("core.components.window.monotonic", return_value=2000):
            initial: int = window.select(self.history, schemas, "", 0, 240000)[1]
            window.usage(SimpleNamespace(input_tokens=4000, input_tokens_details=SimpleNamespace(cached_tokens=3000)))
            self.history.extend([[{"role": "user", "content": "more " * 500}] for _ in range(8)])
            grown: int = window.select(self.history, schemas, "", 0, 240000)[1]
            self.assertGreater(grown, initial + 3000)
            window.usage(SimpleNamespace(input_tokens=4000, input_tokens_details=SimpleNamespace(cached_tokens=10)))
            self.assertLess(window.select(self.history, schemas, "", 0, 240000)[1], grown)
        with patch("core.components.window.monotonic", return_value=5000):
            self.assertLess(window.select(self.history, schemas, "", 0, 240000)[1], grown)
            self.assertGreater(window.select(self.history, schemas, "more context", 1, 240000)[1], 32000)

    def test_only_old_outputs_are_abridged_without_changing_storage(self) -> None:
        output: str = "first " + "стан системи " * 800 + " last"
        history: list[ResponseInputParam] = [self.history[0]]
        identifier: str
        for identifier in ("old", "previous", "current"):
            history.append([
                {"type": "function_call", "name": "lookup", "call_id": identifier, "arguments": "{}"},
                {"type": "function_call_output", "call_id": identifier, "output": output},
            ])
        messages: ResponseInputParam = Window().select(history, [], "", 0, 240000, recent=50000)[0]
        self.assertIn("abridged", messages[2]["output"])
        self.assertTrue(messages[2]["output"].startswith("first "))
        self.assertTrue(messages[2]["output"].endswith(" last"))
        self.assertEqual(messages[4]["output"], output)
        self.assertEqual(messages[6]["output"], output)
        self.assertEqual(history[1][1]["output"], output)

    def test_schema_estimate_tracks_replaced_entries(self) -> None:
        window: Window = Window()
        schemas: list[dict[str, str]] = [{"name": "one"}]
        before: int = window.select(self.history[:1], schemas, "", 0, 240000)[1]
        schemas[0] = {"name": "two", "description": "many words " * 100}
        self.assertGreater(window.select(self.history[:1], schemas, "", 0, 240000)[1], before + 100)
