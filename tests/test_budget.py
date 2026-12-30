"""錢閘驗收。A～I 對應 ChatGPT 第 17 份的案例，期望值改成應有的行為。"""
import asyncio
import json
import os
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("OPENROUTER_API_KEY", "test")
os.environ.setdefault("METACULUS_TOKEN", "test")

from litellm import Choices, Message, ModelResponse, Usage

import xiaowang_budget as xb
import xiaowang_model as xm
from forecasting_tools import BinaryQuestion, DiscreteQuestion, GeneralLlm, MultipleChoiceQuestion, NumericQuestion

GPT = "openrouter/openai/gpt-5.1"
CALL = xm.max_call_usd(GPT)
FULL = CALL * 3 + xb.SIDE_USD  # 用三票的份量測錢閘本身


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
        async with xb.gate().question(FULL):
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
        p = Provider(3.99)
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
            async with xb.gate().question(FULL):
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
            async with xb.gate().question(FULL):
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

    def test_a_dearer_receipt_is_paid_from_the_question_wallet(self):
        """收費比先扣的高時，差額由這題的錢包出；錢包還有錢就不能喊停，總額仍不破上限。"""
        g = self.gate(Provider(3.0))

        async def work():
            async with g.question(1.0):
                g.hold(0.1)
                g.refund(0.1, 0.3)
                g.hold(0.6)
                with self.assertRaises(xb.BudgetStop):
                    g.hold(0.2)
                g.refund(0.6, 0.9)  # 連錢包都不夠付，差額才算到公用

        asyncio.run(work())
        self.assertAlmostEqual(g.booked, 1.2)
        self.assertAlmostEqual(g.reserved, 0)
        self.assertLess(g.room(), 0)

    def test_parallel_votes_draw_from_the_question_wallet(self):
        p = Provider(4 - FULL)
        self.gate(p)

        async def work():
            async with xb.gate().question(FULL):
                return await asyncio.gather(*(self.send(p, reply()) for _ in range(3)))

        self.assertEqual(asyncio.run(work()), [1, 1, 1])

    def test_many_retries_inside_one_question_cannot_pass_the_limit(self):
        p = Provider(2.0)
        self.gate(p)

        async def work():
            async with xb.gate().question(FULL):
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
                    async with xb.gate().question(FULL):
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

    async def factory(self):
        async with xm.question_budget(None) as votes:
            self.assertIsNone(votes)

    def test_factory_model_never_touches_the_gate(self):
        def explode():
            raise AssertionError("不該讀帳單")

        for value in ("", "打錯"):
            with patch.dict(os.environ, {"XIAOWANG_MODEL": value}):
                xb.use(xb.Gate(read_bill=explode))
                asyncio.run(self.factory())
                self.assertEqual(asyncio.run(self.send(Provider(), reply(), llm=GeneralLlm(model="openrouter/openai/gpt-4o"))), 1)

    def test_daily_limit_setting(self):
        for text, expected in (("", 4.0), ("2.5", 2.5), ("99", 5.0), ("abc", 0.0), ("-1", 0.0), ("nan", 0.0)):
            with patch.dict(os.environ, {"XIAOWANG_DAILY_USD": text}):
                self.assertEqual(xb.daily_limit(), expected)

    # 以下對應 ChatGPT 第 20 份
    LITE = "openrouter/google/gemini-3.5-flash-lite"
    SEARCH = {"tools": [{"type": "openrouter:web_search"}]}

    def test_A2_trial_obeys_the_users_own_daily_limit(self):
        with patch.dict(os.environ, {"XIAOWANG_DAILY_USD": "0.5"}):
            self.gate(Provider(), run_limit=2.0)
            self.refused(self.open)
        for name in ("test_bot", "xiaowang_live"):
            text = open(f".github/workflows/{name}.yaml", encoding="utf-8").read()
            self.assertIn("XIAOWANG_DAILY_USD: ${{ vars.XIAOWANG_DAILY_USD }}", text)
            self.assertIn("  queue: max\n", text)
            self.assertNotIn("cancel-in-progress: true", text)

    def test_E2_run_limit_covers_side_models_at_their_highest_price(self):
        """最壞情況：每次都收到扣住的最高價，2 美元整場上限仍不破。"""
        p, sent = Provider(), []
        g = self.gate(p, run_limit=2.0)
        big = GeneralLlm(model=self.LITE)
        for step in range(400):
            llm = None if step % 7 == 0 else big
            before = g.booked
            tokens = 24000 if llm is None else xm.SIDE_MAX_TOKENS
            price = (1.375, 11) if llm is None else (0.54, 4.5)
            cost = (1000 * price[0] + tokens * price[1]) / 1e6
            sent.append(asyncio.run(self.send(p, reply(1000, tokens, cost), llm=llm)))
            self.assertGreaterEqual(g.booked, before)
        self.assertIn(0, sent)
        self.assertLessEqual(p.today, 2.0)

    def test_T2_side_timeout_keeps_the_real_ceiling(self):
        p = Provider()
        g = self.gate(p)
        asyncio.run(self.send(p, TimeoutError(), llm=GeneralLlm(model=self.LITE, extra_body=self.SEARCH)))
        self.assertGreater(g.booked, 0.13)

    def test_side_calls_are_really_capped_and_unknown_models_refused(self):
        p = Provider()
        self.gate(p)
        side = GeneralLlm(model=self.LITE)
        asyncio.run(self.send(p, reply(cost=0.01), llm=side))
        self.assertEqual(side.litellm_kwargs["max_tokens"], xm.SIDE_MAX_TOKENS)
        self.assertEqual(asyncio.run(self.send(p, reply(cost=0.01), llm=GeneralLlm(model="openrouter/x/unknown"))), 0)

    def test_F2_cost_counts_even_without_tokens(self):
        response = reply(cost=0.36)
        response.usage.prompt_tokens = None
        self.assertEqual(xm._receipt(GPT, response), 0.36)

    def test_H2_someone_elses_spending_is_not_called_settled(self):
        p = Provider()
        g = self.gate(p)
        asyncio.run(self.send(p, reply(cost=0.15)))
        p.today += 0.05
        self.assertIn("差額無法歸因", asyncio.run(g.settle(0)))

    def test_P2_contradictory_bills_are_refused(self):
        for bad in (dict(limit_remaining=9), dict(usage_daily=4, limit_remaining=4), dict(limit=0, limit_remaining=0)):
            xb.use(xb.Gate(read_bill=lambda: {**Provider().bill(), **bad}))
            self.refused(self.open)

    def test_P3_provider_balance_is_not_spent_twice(self):
        p = Provider(0.0, cap=1.2)
        self.gate(p)

        async def work():
            async with xm.question_budget(None):
                return sum([await self.send(p, reply(1500, 24000)) for _ in range(10)])

        asyncio.run(work())
        self.assertLessEqual(p.today, 1.2)

    def test_bill_going_backwards_stops_for_good(self):
        p = Provider(1.0)
        g = self.gate(p)
        asyncio.run(self.open())
        p.today = 0.1
        self.refused(self.open)
        p.today = 1.0
        self.refused(self.open)  # 停了就不再復活
        self.assertIn("還沒結清", asyncio.run(self.spent_settle(g)))

    def test_new_utc_day_stops_even_with_money_left(self):
        g = self.gate(Provider(0.5))
        asyncio.run(self.open())
        with patch("xiaowang_budget.datetime") as clock:
            clock.now.return_value = datetime(2099, 1, 1, tzinfo=timezone.utc)
            with self.assertRaisesRegex(xb.BudgetStop, "已換日"):
                g.refresh()
            with self.assertRaisesRegex(xb.BudgetStop, "跨日"):
                g.hold(0.01)

    async def spent_settle(self, g):
        g.booked = 0.1
        return await g.settle(0)


class VotePlanTests(unittest.TestCase):
    ONE, TWO = CALL + xb.SIDE_USD, CALL * 2 + xb.SIDE_USD

    def setUp(self):
        env = patch.dict(os.environ, {"XIAOWANG_MODEL": "gpt-5.1-high", "XIAOWANG_DAILY_USD": ""})
        env.start()
        self.addCleanup(env.stop)

    def votes(self, room, hour, kind=NumericQuestion):
        usd, votes = xm.plan_votes(kind.model_construct(), room, datetime(2027, 1, 4, hour, tzinfo=timezone.utc))
        self.assertAlmostEqual(usd, self.TWO if votes == 2 else self.ONE)
        return votes

    def test_only_number_questions_get_a_second_vote(self):
        self.assertEqual([self.votes(4, 0, k) for k in (NumericQuestion, DiscreteQuestion, BinaryQuestion, MultipleChoiceQuestion)], [2, 2, 1, 1])

    def test_second_vote_needs_money_for_the_rest_of_the_day(self):
        self.assertEqual([self.votes(room, 6) for room in (3.0, 2.0)], [2, 1])
        self.assertEqual([self.votes(2.0, hour) for hour in (6, 18)], [1, 2])  # 同樣的錢，越晚越能用
        self.assertEqual(self.votes(self.TWO - 0.01, 23), 1)

    def test_low_daily_limit_protects_first_votes(self):
        self.assertEqual(self.votes(2.0, 0), 1)

    def test_replay_of_last_round(self):
        """上一輪 57 題的真實時間與題型，用試跑得到的價格：全部答完，且每天不超過 4 美元。"""
        rows = json.loads((Path(__file__).parent / "last_round.json").read_text())
        done = seconds = 0
        for day in sorted({t[:10] for t, _ in rows}):
            spent = 0.0
            for moment, kind in ((t, k) for t, k in rows if t.startswith(day)):
                question = (NumericQuestion if kind in ("numeric", "discrete") else BinaryQuestion).model_construct()
                usd, votes = xm.plan_votes(question, 4 - spent, datetime.fromisoformat(moment))
                if usd <= 4 - spent:
                    spent += 0.04 + 0.054 * votes
                    done, seconds = done + 1, seconds + votes - 1
            self.assertLessEqual(spent, 4)
        self.assertEqual(done, 57)
        self.assertGreaterEqual(seconds, 20)


if __name__ == "__main__":
    unittest.main()
