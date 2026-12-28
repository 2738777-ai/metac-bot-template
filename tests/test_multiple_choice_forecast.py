import unittest
from unittest.mock import AsyncMock, patch

from pydantic import ValidationError

from main import (
    FallTemplateBot2026,
    MultipleChoiceQuestion,
    PredictedOptionList,
    _RawOption,
    _RawOptionList,
    _percent_options_to_list,
)

OPTIONS = ["A", "B", "C", "D", "E"]


def raw(values):
    return _RawOptionList(
        predicted_options=[_RawOption(option_name=n, probability=v) for n, v in zip(OPTIONS, values)]
    )


class PercentFallbackTests(unittest.TestCase):
    def test_converts_the_failing_case_from_question_47371(self):
        result = _percent_options_to_list(raw([50, 20, 15, 10, 5]))
        got = [round(o.probability, 4) for o in result.predicted_options]
        self.assertEqual(got, [0.5, 0.2, 0.15, 0.1, 0.05])

    def test_refuses_lists_that_are_not_percentages(self):
        for values in ([0.5, 0.2, 0.15, 0.1, 0.05], [50, 20, 15, 10, 30], [60, 20, 15, 10, -5], []):
            with self.assertRaises(ValueError):
                _percent_options_to_list(raw(values))

    def test_official_model_still_rejects_percentages(self):
        with self.assertRaises(ValidationError):
            PredictedOptionList(
                predicted_options=[{"option_name": n, "probability": v} for n, v in zip(OPTIONS, [50, 20, 15, 10, 5])]
            )


class MultipleChoiceFlowTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.bot = FallTemplateBot2026(publish_reports_to_metaculus=False)
        self.question = MultipleChoiceQuestion(question_text="Which?", options=OPTIONS)
        model = self.enterContext(patch.object(self.bot, "get_llm")).return_value
        model.invoke = AsyncMock(return_value="A: 50%\nB: 20%\nC: 15%\nD: 10%\nE: 5%")
        self.parser = self.enterContext(patch("main.structure_output"))
        self.enterContext(patch("main.xw.enabled", return_value=False))

    async def test_falls_back_when_parser_returns_percentages(self):
        self.parser.side_effect = [ValueError("less_than_equal"), raw([50, 20, 15, 10, 5])]
        result = await self.bot._multiple_choice_prompt_to_forecast(self.question, "")
        self.assertEqual(self.parser.await_count, 2)
        self.assertAlmostEqual(result.prediction_value.predicted_options[0].probability, 0.5, places=3)

    async def test_normal_decimal_parse_is_unchanged(self):
        good = _percent_options_to_list(raw([50, 20, 15, 10, 5]))
        self.parser.side_effect = None
        self.parser.return_value = good
        result = await self.bot._multiple_choice_prompt_to_forecast(self.question, "")
        self.assertEqual(self.parser.await_count, 1)
        self.assertIs(result.prediction_value, good)

    async def test_still_fails_when_fallback_is_not_percentages(self):
        self.parser.side_effect = [ValueError("bad"), raw([30, 30, 30, 30, 30])]
        with self.assertRaises(ValueError):
            await self.bot._multiple_choice_prompt_to_forecast(self.question, "")

    async def test_parsing_instructions_ask_for_decimals(self):
        self.parser.return_value = _percent_options_to_list(raw([50, 20, 15, 10, 5]))
        await self.bot._multiple_choice_prompt_to_forecast(self.question, "")
        self.assertIn("decimal between 0 and 1", self.parser.call_args.kwargs["additional_instructions"])


if __name__ == "__main__":
    unittest.main()
