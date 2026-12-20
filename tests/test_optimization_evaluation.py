# Перевіряємо визначення меж першої фрази для вимірювання затримки.

import unittest

from evaluation.optimization.phrases import first_clause
from senko.phrases import LOCAL_FIRST_CLAUSE


class ClauseTests(unittest.TestCase):
    def test_short_first_local_clause_keeps_greeting_and_decimal_together(
        self,
    ) -> None:
        prefix: str = "Привіт, на вулиці 23,5 градуса, "
        self.assertEqual(
            first_clause(prefix + "можна гуляти", LOCAL_FIRST_CLAUSE), prefix
        )
        self.assertEqual(
            first_clause(prefix + "можна гуляти", 80), prefix + "можна гуляти"
        )

    def test_preserve_abbreviations_numbers_and_partial_stream_deltas(
        self,
    ) -> None:
        text: str = "У м. Київ о 12:45 було 23,5 градуса і 3.14 км"
        for index in range(len(text)):
            self.assertEqual(first_clause(text[:index], 1), text[:index])

        self.assertEqual(first_clause(text + ", ще частина", 1), text + ", ")
        self.assertEqual(first_clause(text + ","), text + ",")
        self.assertEqual(
            first_clause(text + " — продовження", 1), text + " — "
        )
