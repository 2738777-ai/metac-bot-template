"""決定和執行要一致（ChatGPT 第 38 份）：用真的 forecasting_tools 套件跑整題，只有模型回應是假的。"""
import asyncio
import os
import unittest
from datetime import datetime
from unittest.mock import patch

os.environ.setdefault("OPENROUTER_API_KEY", "test")
os.environ.setdefault("METACULUS_TOKEN", "test")

from forecasting_tools import BinaryQuestion, NumericQuestion
from litellm import Choices, Message, ModelResponse, Usage

import xiaowang_budget as xb
import xiaowang_model as xm

BRAIN, SEARCH, MINI = "openrouter/openai/gpt-5.1", "openrouter/google/gemini-3.5-flash-lite", "openrouter/openai/gpt-4o-mini"
TIME = dict(background_info="", resolution_criteria="", fine_print="", close_time=datetime(2027, 1, 1), scheduled_resolution_time=datetime(2027, 1, 1))
PERCENTILES = "[" + ",".join('{"percentile": %s, "value": %s}' % p for p in ((0.1, 10), (0.2, 20), (0.4, 40), (0.6, 60), (0.8, 80), (0.9, 90))) + "]"


def number(name="n"):
    return NumericQuestion(question_text=name, page_url=name, upper_bound=100, lower_bound=0, open_upper_bound=False, open_lower_bound=False, zero_point=None, cdf_size=201, **TIME)


def binary(name="b"):
    return BinaryQuestion(question_text=name, page_url=name, **TIME)


class VoteExecutionTests(unittest.TestCase):
    def play(self, questions, today=0.0, fail_vote=None, hour=0):
        """fail_vote：第幾次作答呼叫開始逾時（該票的重問也一起逾時）。"""
        self.addCleanup(xb.use, xb.gate())
        sent, real = [], xm.plan_votes
        gate = xb.Gate(read_bill=lambda: dict(usage_daily=today, limit=5, limit_remaining=5 - today, limit_reset="daily"))
        xb.use(gate)

        async def fake(**kw):
            sent.append(kw["model"])
            order = sent.count(BRAIN)
            await asyncio.sleep(0)
            if kw["model"] == BRAIN and fail_vote and order >= fail_vote:
                raise TimeoutError
            asked = str(kw["messages"])
            text = "理由\nProbability: 60%" if kw["model"] != MINI else PERCENTILES if "percentile" in asked.lower() else '{"prediction_in_decimal": 0.6}'
            return ModelResponse(choices=[Choices(message=Message(content=text))], usage=Usage(prompt_tokens=100, completion_tokens=100, total_tokens=200, cost=0.01))

        clock = lambda question, room: real(question, room, datetime(2027, 1, 4, hour))
        env = {"XIAOWANG_MODEL": "gpt-5.1-high", "XIAOWANG_LENS": "", "XIAOWANG_MARKET_FIRST": "", "XIAOWANG_DAILY_USD": ""}
        with patch.dict(os.environ, env), patch.object(xm, "plan_votes", clock), patch("forecasting_tools.ai_models.general_llm.acompletion", fake), patch("asyncio.sleep", new=self.quick(asyncio.sleep)):
            from main import FallTemplateBot2026

            bot = FallTemplateBot2026(predictions_per_research_report=xm.votes(), publish_reports_to_metaculus=False, llms={"default": FallTemplateBot2026._llm_config_defaults()["default"], "researcher": SEARCH, "parser": MINI, "summarizer": MINI})

            async def run():
                return await asyncio.gather(*(bot.forecast_question(q, return_exceptions=True) for q in questions))

            return asyncio.run(run()), sent, gate

    @staticmethod
    def quick(real):
        async def sleep(seconds, *args):
            return await real(0, *args)

        return sleep

    def test_falling_budget_falls_from_two_votes_to_one_to_none(self):
        """第 38 份的金額表。晚上 23 點，後面幾乎沒有題要保留。"""
        for left, expected in ((4.0, 2), (1.107, 2), (0.788, 2), (0.787, 1), (0.50, 1), (0.4691, 1), (0.468, 0)):
            (report,), sent, gate = self.play([number()], today=4 - left, hour=23)
            self.assertEqual((left, sent.count(BRAIN)), (left, expected))
            self.assertEqual(isinstance(report, BaseException), expected == 0, f"{left}: {report}")
            self.assertAlmostEqual(gate.reserved, 0)

    def test_two_votes_share_one_research(self):
        (report,), sent, _ = self.play([number()])
        self.assertFalse(isinstance(report, BaseException), report)
        self.assertEqual((sent.count(SEARCH), sent.count(BRAIN)), (1, 2))

    def test_second_vote_timeout_keeps_the_first(self):
        (report,), sent, gate = self.play([number()], fail_vote=2)
        self.assertFalse(isinstance(report, BaseException), report)
        self.assertGreater(sent.count(BRAIN), 1)
        self.assertGreater(gate.booked - gate.receipts, 0.2)  # 沒收據的錢繼續扣住

    def test_only_vote_timeout_gives_no_answer(self):
        (report,), _, gate = self.play([binary()], fail_vote=1)
        self.assertIsInstance(report, BaseException)
        self.assertAlmostEqual(gate.reserved, 0)

    def test_each_question_gets_its_own_votes_when_started_together(self):
        order = [number("a"), binary("b"), number("c"), binary("d")]
        with self.assertLogs("main", "INFO") as log:
            reports, sent, _ = self.play(order)
        self.assertFalse([r for r in reports if isinstance(r, BaseException)])
        planned = sorted(line.split("這題問 ")[1] for line in log.output if "這題問 " in line)
        self.assertEqual(planned, ["1 票：b", "1 票：d", "2 票：a", "2 票：c"])
        self.assertEqual((sent.count(SEARCH), sent.count(BRAIN)), (4, 6))


if __name__ == "__main__":
    unittest.main()
