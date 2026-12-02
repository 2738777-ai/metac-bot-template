import asyncio
import unittest
from unittest.mock import AsyncMock, patch

import httpx
from forecasting_tools import structure_output as sdk_structure_output
from litellm import RateLimitError

from main import (
    BinaryPrediction,
    BinaryQuestion,
    FallTemplateBot2026,
    GeneralLlm,
    _PacedOpenRouterReasoner,
)


class BinaryForecastTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.bot = FallTemplateBot2026(publish_reports_to_metaculus=False)
        self.question = BinaryQuestion(question_text="Will the event happen?")
        model = self.enterContext(patch.object(self.bot, "get_llm")).return_value
        self.reasoner = model.invoke = AsyncMock()
        self.parser = self.enterContext(patch("main.structure_output"))

    async def forecast(self, reasoning, parsed_value=0.5):
        self.reasoner.return_value = reasoning
        self.parser.return_value = BinaryPrediction(prediction_in_decimal=parsed_value)
        return await self.bot._run_forecast_on_binary(self.question, "")

    async def test_rejects_missing_ambiguous_and_out_of_range_answers(self):
        for reasoning in (
            "",
            "There is a chance, but the evidence is incomplete.",
            "Probability: 85%\nThis is an intermediate scenario.",
            "Probability: 85% or 50%",
            "Probability: 85%, 0-100",
            "Probability: 100.1%",
            '"Probability: 85%',
            "Probability: 85%\n```python",
            "Probability: 85%\n```\n```",
            "Probability: 85%\n```\nNot ready to forecast.",
        ):
            with self.subTest(reasoning=reasoning):
                with self.assertRaisesRegex(ValueError, "Binary forecast"):
                    await self.forecast(reasoning)
        self.parser.assert_not_awaited()

    async def test_rejects_parser_value_that_differs_from_final_answer(self):
        for parsed_value in (0.5, 0.85101):
            with self.subTest(parsed_value=parsed_value):
                with self.assertRaisesRegex(ValueError, "does not match"):
                    await self.forecast("Probability: 85%", parsed_value)

    async def test_accepts_explicit_final_answers(self):
        for reasoning, expected in (
            ("A scenario has a 50% chance.\nProbability: 16.67%\n", 0.1667),
            ("The final answer is: Probability: 50%.", 0.5),
            ("**Probability:** 85%", 0.85),
            ("**Final answer:** **Probability: 85%**", 0.85),
            ('Reasoning\n"Probability: 85%"', 0.85),
            ("`Probability: 85%`", 0.85),
            ("- Probability: 85%", 0.85),
            ("### Probability: 85%", 0.85),
            ("Probability: 85%\n```", 0.85),
            ("```text\nProbability: 85%\n\n```\n", 0.85),
            ("1. 「Probability：85%」", 0.85),
        ):
            with self.subTest(reasoning=reasoning):
                forecast = await self.forecast(reasoning, expected)
                self.assertAlmostEqual(forecast.prediction_value, expected)
                self.assertEqual(forecast.reasoning, reasoning)

    async def test_rounding_tolerance_preserves_the_declared_value(self):
        for reasoning, parsed, declared in (
            ("Probability: 16.67%", 0.167, 0.1667),
            ("Probability: 85%", 0.85000001, 0.85),
            ("Probability: 85%", 0.851, 0.85),
        ):
            with self.subTest(reasoning=reasoning, parsed=parsed):
                forecast = await self.forecast(reasoning, parsed)
                self.assertAlmostEqual(forecast.prediction_value, declared)

    async def test_sdk_samples_may_round_differently_but_both_must_agree_with_raw(self):
        self.parser.side_effect = sdk_structure_output
        with patch(
            "forecasting_tools.helpers.structure_output._structure_output_single_sample",
            side_effect=[BinaryPrediction(prediction_in_decimal=v) for v in (0.1667, 0.167)],
        ) as sample:
            forecast = await self.forecast("Probability: 16.67%")
        self.assertEqual(sample.await_count, 2)
        self.assertAlmostEqual(forecast.prediction_value, 0.1667)

        with patch(
            "forecasting_tools.helpers.structure_output._structure_output_single_sample",
            side_effect=[BinaryPrediction(prediction_in_decimal=v) for v in (0.1667, 0.5)],
        ):
            with self.assertRaisesRegex(ValueError, "does not match"):
                await self.forecast("Probability: 16.67%")

    async def test_keeps_original_and_lens_submission_bounds(self):
        for lens_enabled, lower, upper in ((False, 0.01, 0.99), (True, 0.02, 0.98)):
            with self.subTest(lens_enabled=lens_enabled), patch("main.xw.enabled", return_value=lens_enabled):
                self.assertEqual((await self.forecast("Probability: 0%", 0)).prediction_value, lower)
                self.assertEqual((await self.forecast("Probability: 100%", 1)).prediction_value, upper)

    async def test_keeps_existing_parser_rejection(self):
        self.parser.side_effect = ValueError("Already resolved")
        with self.assertRaisesRegex(ValueError, "Already resolved"):
            await self.forecast("Probability: 95%", 0.95)


class OpenRouterPacingTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.model = _PacedOpenRouterReasoner(
            GeneralLlm(model="openrouter/openai/gpt-4o", temperature=0.3)
        )
        self.now = 0.0
        self.calls = []
        self.enterContext(patch("main.monotonic", side_effect=lambda: self.now))
        self.enterContext(patch("main.time", side_effect=lambda: 1_796_134_400 + self.now))
        self.enterContext(patch("main.asyncio.sleep", side_effect=self.advance_clock))

    async def advance_clock(self, seconds):
        self.now += seconds

    async def test_parallel_samples_start_four_seconds_apart(self):
        async def respond(prompt):
            self.calls.append(self.now)
            return prompt

        with patch.object(GeneralLlm, "_call_litellm", side_effect=respond):
            answers = await asyncio.gather(
                *(self.model._call_litellm(str(sample)) for sample in range(5))
            )
        self.assertEqual(answers, ["0", "1", "2", "3", "4"])
        self.assertEqual(self.calls, [0, 4, 8, 12, 16])
        self.assertEqual(self.model.litellm_kwargs["num_retries"], 0)

    async def test_429_delays_other_samples_through_observed_reset_time(self):
        async def respond(prompt):
            self.calls.append(self.now)
            if prompt == "first":
                raise RateLimitError(
                    message="OpenRouter rate limit",
                    model=self.model.model,
                    llm_provider="openrouter",
                    response=httpx.Response(
                        429,
                        request=httpx.Request("POST", "https://openrouter.ai/api/v1/chat/completions"),
                        json={"error": {"metadata": {"headers": {
                            "X-RateLimit-Reset": "1796134430000",
                        }}}},
                    ),
                )
            return prompt

        with patch.object(GeneralLlm, "_call_litellm", side_effect=respond):
            first, second = await asyncio.gather(
                self.model._call_litellm("first"),
                self.model._call_litellm("second"),
                return_exceptions=True,
            )
        self.assertIsInstance(first, RateLimitError)
        self.assertEqual(second, "second")
        self.assertEqual(self.calls, [0, 30])
