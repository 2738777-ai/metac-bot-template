import unittest
from unittest.mock import AsyncMock, patch

from pydantic import ValidationError

from main import (
    FallTemplateBot2026,
    MultipleChoiceQuestion,
    PredictedOptionList,
    _RawOption,
    _RawOptionList,
    _match_option_names,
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


def listed(names, values):
    return PredictedOptionList(predicted_options=[{"option_name": n, "probability": v} for n, v in zip(names, values)])


class OptionNameTests(unittest.TestCase):
    OFFICIAL = ["Final", "Last Call", "Review", "Any other status, or EIP-8560 no longer listed on eips.ethereum.org"]

    def test_repairs_the_failing_vote_from_question_47388(self):
        vote = listed(["Final", "Last Call", "Review", "Any other status, or EIP-8560 no longer listed"], [0.05, 0.7, 0.15, 0.1])
        fixed = _match_option_names(vote, self.OFFICIAL).predicted_options
        self.assertEqual([o.option_name for o in fixed], self.OFFICIAL)
        self.assertEqual([round(o.probability, 4) for o in fixed], [0.05, 0.7, 0.15, 0.1])

    def test_exact_names_pass_through_untouched_in_any_order(self):
        vote = listed(self.OFFICIAL[::-1], [0.1, 0.2, 0.3, 0.4])
        self.assertIs(_match_option_names(vote, self.OFFICIAL), vote)

    def test_never_guesses(self):
        ranges = ["Less than 100 units sold", "Less than 1000 units sold", "More"]
        for names, official in (
            (["Less than 10", "Less than 100 units sold", "More"], ranges),  # 太短
            (["Less than 100", "Less than 100", "More"], ranges),  # 有兩個可能
            (["Less than 100 units sold", "Less than 100 units sold", "More"], ranges),  # 重複
            (["Final", "Last Call", "Something else entirely"], ["Final", "Last Call", "Review"]),
            (["Final", "Last Call"], ["Final", "Last Call", "Review"]),
        ):
            with self.assertRaises(ValueError):
                _match_option_names(listed(names, [0.5, 0.3, 0.2]), official)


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
