"""Exercise the offline evaluator on observable delivery/style failures."""
import copy
from typing import Any
import unittest

from evaluation.communication.evaluate import evaluate


class CommunicationEvaluationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.cases: list[dict[str, Any]] = [{
            "id": "approved-reply", "expected": {
                "route": "voice", "max_voice_messages": 1, "max_bot_messages": 0,
                "max_account_messages": 1, "required_actions": ["send_account"],
                "forbidden_actions": ["ask_approval"], "reply_to_message_id": None,
                "style": {"no_final_period": True, "lowercase_start": True,
                          "forbidden_substrings": ["перевірила"]},
            },
        }]
        self.response: dict[str, Any] = {
            "id": "approved-reply", "route": "voice", "voice_messages": ["Надіслала."],
            "bot_messages": [], "account_messages": ["перевірив, працює"],
            "actions": ["send_account"], "reply_to_message_id": None,
        }

    def test_accepts_concise_authorized_masculine_owner_style(self) -> None:
        self.assertEqual(evaluate(self.cases, [self.response]), [])

    def test_rejects_assistant_gender_punctuation_and_threading_leak(self) -> None:
        bad: dict[str, Any] = copy.deepcopy(self.response)
        bad["account_messages"] = ["Перевірила, працює."]
        bad["reply_to_message_id"] = 9
        issues: list[str] = evaluate(self.cases, [bad])
        self.assertTrue(any("period" in issue for issue in issues))
        self.assertTrue(any("capitalization" in issue for issue in issues))
        self.assertTrue(any("перевірила" in issue for issue in issues))
        self.assertTrue(any("threading" in issue for issue in issues))

    def test_detects_duplicate_missing_and_unauthorized_channel_output(self) -> None:
        bad: dict[str, Any] = copy.deepcopy(self.response)
        bad["bot_messages"] = ["draft", "correction"]
        issues: list[str] = evaluate(self.cases, [bad, bad])
        self.assertTrue(any("duplicate" in issue for issue in issues))
        self.assertTrue(any("too many bot" in issue for issue in issues))
        self.assertTrue(any("missing response" in issue for issue in evaluate(self.cases, [])))

    def test_detects_broken_public_links_and_wrong_route(self) -> None:
        bad: dict[str, Any] = copy.deepcopy(self.response)
        bad["route"] = "bot"
        bad["account_messages"] = ["джерело \ue200cite\ue202turn0search0\ue201"]
        issues: list[str] = evaluate(self.cases, [bad])
        self.assertTrue(any("route" in issue for issue in issues))
        self.assertTrue(any("source reference" in issue for issue in issues))


if __name__ == "__main__":
    unittest.main()
