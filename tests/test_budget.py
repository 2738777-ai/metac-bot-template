"""錢閘驗收。A～I 對應 ChatGPT 第 17 份的案例，期望值改成應有的行為。"""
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

GPT = "openrouter/openai/gpt-5.1"
CALL = xm.max_call_usd(GPT)
FULL = CALL * 3 + xb.SIDE_USD


class Provider:
    """假供應商：記真帳，用每日上限擋；lag＝帳單晚到的金額。"""

    def __init__(self, today=0.0, cap=5.0, reset="daily"):
        self.today, self.cap, self.reset, self.lag, self.reads = today, cap, reset, 0.0, 0

    def bill(self):
        self.reads += 1
        seen = self.today - self.lag
        left = None if self.cap is None else max(0, self.cap - seen)
        return dict(usage_daily=seen, limit=self.cap, limit_remaining=left, limit_reset=self.reset)


def reply(n=3000, k=8000, cost=None):
    extra = {} if cost is None else {"cost": cost}
    return ModelResponse(choices=[Choices(message=Message(content="ok"))], usage=Usage(prompt_tokens=n, completion_tokens=k, total_tokens=n + k, **extra))


class BudgetTests(unittest.TestCase):
    def setUp(self):
        self.addCleanup(xb.use, xb.gate())
        env = patch.dict(os.environ, {"XIAOWANG_MODEL": "gpt-5.1-high", "XIAOWANG_DAILY_USD": ""})
        env.start()
        self.addCleanup(env.stop)

    def gate(self, provider, **kw):
        g = xb.Gate(read_bill=provider.bill, **kw)
        xb.use(g)
        return g

    async def send(self, provider, result, prompt="題目", llm=None):
        """送一次；假供應商照實收錢。回傳有沒有真的送出去。"""
        llm = llm or xm.pick(GeneralLlm(model="openrouter/openai/gpt-4o"))
        sent = []

        async def fake(**kw):
            sent.append(kw)
            if isinstance(result, Exception):
                raise result
            u = result.usage
            provider.today += getattr(u, "cost", None) or (u.prompt_tokens * 1.375 + u.completion_tokens * 11) / 1e6
            return result

        with patch("forecasting_tools.ai_models.general_llm.acompletion", fake):
            try:
                await llm._call_litellm(prompt)
            except (xb.BudgetStop, TimeoutError):
                pass
        return len(sent)

    def refused(self, coro_fn):
        with self.assertRaises(xb.BudgetStop):
            asyncio.run(coro_fn())

    async def open(self):
        async with xm.question_budget():
            pass

    def test_A_trial_shares_the_day_with_the_live_bot(self):
        self.gate(Provider(3.9), run_limit=2.0)
        self.refused(self.open)

    def test_B_outside_spending_is_seen_before_the_next_question(self):
        p = Provider(2.0)
        self.gate(p)
        asyncio.run(self.open())
        p.today += 1.5
        self.refused(self.open)

    def test_B_C_provider_cap_is_required(self):
        for p in (Provider(cap=None), Provider(cap=5.01), Provider(reset=None), Provider(reset="monthly")):
            self.gate(p)
            self.refused(self.open)

    def test_C_provider_remaining_is_respected_when_the_daily_figure_lags(self):
        p = Provider(0.0)
        g = xb.Gate(read_bill=lambda: {**p.bill(), "limit_remaining": 0.5})
        xb.use(g)
        self.refused(self.open)

    def test_C_run_waits_for_the_bill_and_says_so_if_it_never_comes(self):
        p = Provider()
        g = self.gate(p)
        asyncio.run(self.send(p, reply()))
        p.lag = p.today
        self.assertIn("還沒結清", asyncio.run(g.settle(0)))
        p.lag = 0
        self.assertIn("帳單已追上收據", asyncio.run(g.settle(0)))

    def test_D_long_prompt_is_paid_for_up_front_or_not_sent(self):
        p = Provider(3.67)
        g = self.gate(p)
        self.assertEqual(asyncio.run(self.send(p, reply(60000, 24000), "x" * 60000)), 0)
        self.assertEqual(g.booked, 0)
        self.assertEqual(asyncio.run(self.send(p, reply(10, 24000), "x")), 1)
        self.assertLessEqual(p.today, 4)

    def test_E_side_models_pass_the_same_gate(self):
        p = Provider(3.97)
        self.gate(p)
        side = GeneralLlm(model="openrouter/google/gemini-3.5-flash-lite")
        self.assertEqual(asyncio.run(self.send(p, reply(cost=0.08), llm=side)), 0)
        p.today = 1.0
        g = self.gate(p)
        asyncio.run(self.send(p, reply(cost=0.08), llm=side))
        self.assertAlmostEqual(g.booked, 0.08)

    def test_F_higher_of_receipt_and_list_price(self):
        for cost, expected in ((0.15, 0.15), (0.01, 0.092125), (None, 0.092125)):
            p = Provider()
            g = self.gate(p)
            asyncio.run(self.send(p, reply(cost=cost)))
            self.assertAlmostEqual(g.booked, expected)

    def test_G_next_question_starts_only_with_its_own_full_wallet(self):
        p = Provider(4 - FULL * 2)
        self.gate(p)
        running, peak, done = [0], [0], []

        async def one(tries):
            async with xm.question_budget():
                running[0] += 1
                peak[0] = max(peak[0], running[0])
                sent = [await self.send(p, reply(39000, 24000)) for _ in range(tries)]
                await asyncio.sleep(0)
                running[0] -= 1
                done.append(sum(sent))

        async def both():
            return await asyncio.gather(one(4), one(3), return_exceptions=True)

        results = asyncio.run(both())
        self.assertEqual(peak[0], 1)
        self.assertTrue(results[1] is None and done[1] == 3 or isinstance(results[1], xb.BudgetStop))
        self.assertLessEqual(p.today, 4 + 1e-9)

    def test_I_unused_money_comes_back(self):
        g = self.gate(Provider())
        for _ in range(10):
            asyncio.run(self.open())  # 也順便驗證：換一個事件迴圈，鎖不會壞
        self.assertAlmostEqual(g.room(), 4)

        async def boom():
            async with xm.question_budget():
                raise ValueError

        with self.assertRaises(ValueError):
            asyncio.run(boom())
        self.assertAlmostEqual(g.room(), 4)

    def test_queue_works_across_two_event_loops(self):
        self.gate(Provider())

        async def crowd():
            await asyncio.gather(*(self.open() for _ in range(5)))

        asyncio.run(crowd())
        asyncio.run(crowd())

    def test_parallel_votes_draw_from_the_question_wallet(self):
        p = Provider(4 - FULL)
        self.gate(p)

        async def work():
            async with xm.question_budget():
                return await asyncio.gather(*(self.send(p, reply()) for _ in range(3)))

        self.assertEqual(asyncio.run(work()), [1, 1, 1])

    def test_many_retries_inside_one_question_cannot_pass_the_limit(self):
        p = Provider(2.0)
        self.gate(p)

        async def work():
            async with xm.question_budget():
                return sum([await self.send(p, reply(1500, 24000)) for _ in range(20)])

        self.assertEqual(asyncio.run(work()), 7)
        self.assertLessEqual(p.today, 4)

    def test_timeout_keeps_the_highest_price(self):
        p = Provider()
        g = self.gate(p)
        asyncio.run(self.send(p, TimeoutError()))
        self.assertGreater(g.booked, 0.26)
        self.assertEqual(g.receipts, 0)

    def test_bad_bills_send_nothing(self):
        good = Provider().bill()

        def broken():
            raise ConnectionError

        readers = [broken, lambda: {}] + [lambda k=k, v=v: {**good, k: v} for k in ("usage_daily", "limit_remaining") for v in (float("nan"), -1, None, "x")]
        for reader in readers:
            xb.use(xb.Gate(read_bill=reader))
            self.assertEqual(asyncio.run(self.send(Provider(), reply())), 0)

    def test_every_mix_of_results_stays_under_both_walls(self):
        async def day(limit, pattern):
            p = Provider()
            self.gate(p, limit=lambda: limit)
            for question in range(6):
                try:
                    async with xm.question_budget():
                        for step in range(5):
                            kind = pattern // 3 ** step % 3
                            await self.send(p, (reply(1500, 24000), reply(), TimeoutError())[kind])
                            if kind == 2:
                                p.today += 0.26  # 逾時仍被收錢
                except xb.BudgetStop:
                    break
            return p.today

        for limit in (0.1, 1.0, 2.0, 4.0):
            for pattern in range(3 ** 5):
                self.assertLessEqual(asyncio.run(day(limit, pattern)), limit + 1e-9)

    def test_factory_model_never_touches_the_gate(self):
        def explode():
            raise AssertionError("不該讀帳單")

        for value in ("", "打錯"):
            with patch.dict(os.environ, {"XIAOWANG_MODEL": value}):
                xb.use(xb.Gate(read_bill=explode))
                asyncio.run(self.open())
                self.assertEqual(asyncio.run(self.send(Provider(), reply(), llm=GeneralLlm(model="openrouter/openai/gpt-4o"))), 1)

    def test_daily_limit_setting(self):
        for text, expected in (("", 4.0), ("2.5", 2.5), ("99", 5.0), ("abc", 0.0), ("-1", 0.0), ("nan", 0.0)):
            with patch.dict(os.environ, {"XIAOWANG_DAILY_USD": text}):
                self.assertEqual(xb.daily_limit(), expected)


if __name__ == "__main__":
    unittest.main()
