"""整隻小王用假回應跑一題：研究、作答、解析都必須經過錢閘，且不連網、不交卷。"""
import asyncio
import os
import unittest
from datetime import datetime
from unittest.mock import patch

os.environ.setdefault("OPENROUTER_API_KEY", "test")
os.environ.setdefault("METACULUS_TOKEN", "test")

from forecasting_tools import BinaryQuestion
from litellm import Choices, Message, ModelResponse, Usage

import xiaowang_budget as xb


class EndToEnd(unittest.TestCase):
    def run_bot(self, today, model="gpt-5.1-high", planned=None):
        self.addCleanup(xb.use, xb.gate())
        sent, held = [], []

        async def fake(**kw):
            sent.append(kw["model"])
            held.append(gate.booked)
            text = '{"prediction_in_decimal": 0.6}' if "4o-mini" in kw["model"] else "理由\nProbability: 60%"
            return ModelResponse(
                choices=[Choices(message=Message(content=text))],
                usage=Usage(prompt_tokens=100, completion_tokens=100, total_tokens=200, cost=0.01),
            )

        gate = xb.Gate(read_bill=lambda: dict(usage_daily=today, limit=5, limit_remaining=5 - today, limit_reset="daily"))
        xb.use(gate)
        with patch.dict(os.environ, {"XIAOWANG_MODEL": model, "XIAOWANG_LENS": "", "XIAOWANG_MARKET_FIRST": ""}):
            import xiaowang_model
            from main import FallTemplateBot2026

            plan = patch.object(xiaowang_model, "plan_votes", planned or xiaowang_model.plan_votes)
            with plan, patch("forecasting_tools.ai_models.general_llm.acompletion", fake):
                bot = FallTemplateBot2026(
                    predictions_per_research_report=xiaowang_model.votes(),
                    publish_reports_to_metaculus=False,
                    llms={"default": FallTemplateBot2026._llm_config_defaults()["default"], "researcher": "openrouter/google/gemini-3.5-flash-lite", "parser": "openrouter/openai/gpt-4o-mini", "summarizer": "openrouter/openai/gpt-4o-mini"},
                )
                question = BinaryQuestion(question_text="q", page_url="u", background_info="", resolution_criteria="", fine_print="", close_time=datetime(2027, 1, 1), scheduled_resolution_time=datetime(2027, 1, 1))
                report = asyncio.run(bot.forecast_question(question, return_exceptions=True))
        return report, sent, held, gate

    def test_every_call_of_a_whole_question_is_booked(self):
        report, sent, held, gate = self.run_bot(0.0)
        self.assertFalse(isinstance(report, BaseException), report)
        self.assertEqual(sent.count("openrouter/openai/gpt-5.1"), 1)
        self.assertIn("openrouter/google/gemini-3.5-flash-lite", sent)
        self.assertIn("openrouter/openai/gpt-4o-mini", sent)
        self.assertTrue(all(h > 0 for h in held))
        self.assertAlmostEqual(gate.booked, 0.01 * len(sent))
        self.assertAlmostEqual(gate.reserved, 0)

    def test_planned_votes_are_really_asked(self):
        for count in (2, 1):
            report, sent, _, gate = self.run_bot(0.0, planned=lambda question, room: (1.0, count))
            self.assertFalse(isinstance(report, BaseException), report)
            self.assertEqual(sent.count("openrouter/openai/gpt-5.1"), count)
            self.assertAlmostEqual(gate.reserved, 0)

    def test_without_money_not_even_research_is_sent(self):
        report, sent, _, _ = self.run_bot(3.6)
        self.assertIsInstance(report, BaseException)
        self.assertIn("這題先不做", str(report))
        self.assertEqual(sent, [])


if __name__ == "__main__":
    unittest.main()
