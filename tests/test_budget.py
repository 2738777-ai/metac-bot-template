import asyncio
import os
import unittest
from unittest.mock import patch

os.environ.setdefault("OPENROUTER_API_KEY", "test")
os.environ.setdefault("METACULUS_TOKEN", "test")

from litellm import Choices, Message, ModelResponse, Usage

import xiaowang_budget as xb
import xiaowang_model as xm
from forecasting_tools import GeneralLlm

CALL = xm.max_call_usd("openrouter/openai/gpt-5.1")


def reply(tokens=8000):
    return ModelResponse(choices=[Choices(message=Message(content="ok"))], usage=Usage(prompt_tokens=3000, completion_tokens=tokens, total_tokens=3000 + tokens))


class BudgetTests(unittest.TestCase):
    def setUp(self):
        self.old = xb.gate()
        self.addCleanup(xb.use, self.old)

    def gate(self, limit=2.0, spent=0.0):
        g = xb.Gate(limit=lambda: limit, read_spent=lambda: spent)
        xb.use(g)
        return g

    def call(self, side_effect):
        with patch.dict(os.environ, {"XIAOWANG_MODEL": "gpt-5.1-high"}):
            llm = xm.pick(GeneralLlm(model="openrouter/openai/gpt-4o"))
        with patch("forecasting_tools.ai_models.general_llm.acompletion", side_effect=side_effect) as sent:
            try:
                asyncio.run(llm._call_litellm("題目"))
            except Exception as error:
                return sent.call_count, error
        return sent.call_count, None

    def test_the_fake_bill_that_overspent_before_cannot_happen(self):
        """ChatGPT 第 14 份：上限 2 美元，第一題花 1.30，舊版放行第二題，最後 2.20。"""
        g = self.gate(limit=2.0)
        g.held = 1.30
        with self.assertRaises(xb.BudgetStop):
            g.hold(0.90)
        self.assertEqual(g.held, 1.30)

    def test_total_never_passes_the_limit_for_any_mix_of_results(self):
        for limit in (0.1, 1.0, 2.0, 4.0):
            for pattern in range(3 ** 5):
                g, real = self.gate(limit=limit), 0.0
                for step in range(20):
                    kind = pattern // 3 ** (step % 5) % 3
                    try:
                        g.hold(CALL)
                    except xb.BudgetStop:
                        break
                    paid = (CALL, 0.06, CALL)[kind]  # 用滿、一般、付了錢但沒收據
                    real += paid
                    g.refund(CALL, None if kind == 2 else paid)
                self.assertLessEqual(real, limit + 1e-9)

    def test_no_money_means_nothing_is_sent(self):
        self.gate(limit=0.1)
        sent, error = self.call([reply()])
        self.assertEqual(sent, 0)
        self.assertIsInstance(error, xb.BudgetStop)

    def test_receipt_refunds_but_failure_keeps_the_highest_price(self):
        g = self.gate()
        self.assertEqual(self.call([reply()])[0], 1)
        self.assertAlmostEqual(g.held, (3000 * 1.375 + 8000 * 11) / 1e6)
        before = g.held
        self.call([TimeoutError()])
        self.assertAlmostEqual(g.held - before, CALL)

    def test_unreadable_bill_spends_nothing(self):
        def broken():
            raise ConnectionError
        for reader in (broken, lambda: float("nan"), lambda: -1):
            xb.use(xb.Gate(limit=lambda: 4, read_spent=reader))
            sent, error = self.call([reply()])
            self.assertEqual(sent, 0)
            self.assertIsInstance(error, xb.BudgetStop)

    def test_two_questions_cannot_share_the_same_money(self):
        g = self.gate(limit=CALL * 3 + xb.SIDE_USD + 0.5)
        asyncio.run(xb.ensure_question_fits(CALL, 3))
        with self.assertRaises(xb.BudgetStop):
            asyncio.run(xb.ensure_question_fits(CALL, 3))
        for _ in range(3):
            g.hold(CALL)  # 第一題的三票都還有錢

    def test_factory_model_never_touches_the_gate(self):
        def explode():
            raise AssertionError("不該讀帳單")
        xb.use(xb.Gate(read_spent=explode))
        for value in ("", "打錯"):
            with patch.dict(os.environ, {"XIAOWANG_MODEL": value}):
                asyncio.run(xm.ensure_question_fits())

    def test_daily_limit_setting(self):
        for text, expected in (("", 4.0), ("2.5", 2.5), ("99", 5.0), ("abc", 0.0), ("-1", 0.0), ("nan", 0.0)):
            with patch.dict(os.environ, {"XIAOWANG_DAILY_USD": text}):
                self.assertEqual(xb.daily_limit(), expected)

    def test_late_bill_is_waited_for(self):
        import xiaowang_trial
        bills = iter([0.263, 0.3765, 0.3765])
        self.assertEqual(asyncio.run(xiaowang_trial.settled_usage(lambda: next(bills), 0)), 0.3765)


if __name__ == "__main__":
    unittest.main()
