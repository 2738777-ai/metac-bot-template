"""小王研究員：不連網、不花錢。模型回應是劇本，網頁是假的；其餘（錢閘、套件、解析）都是真的。"""
import asyncio
import json
import os
import socket
import unittest
from datetime import date, datetime
from unittest.mock import patch

os.environ.setdefault("OPENROUTER_API_KEY", "test")
os.environ.setdefault("METACULUS_TOKEN", "test")

from forecasting_tools import BinaryQuestion, NumericQuestion
from litellm import Choices, Message, ModelResponse, Usage

import xiaowang_agent as xa
import xiaowang_budget as xb
import xiaowang_model as xm

BRAIN, SEARCH, MINI = "openrouter/google/gemini-3.8-flash", "openrouter/google/gemini-3.5-flash-lite", "openrouter/openai/gpt-4o-mini"
TIME = dict(background_info="", resolution_criteria="", fine_print="", close_time=datetime(2027, 1, 1), scheduled_resolution_time=datetime(2027, 1, 1))
PERCENTILES = "[" + ",".join('{"percentile": %s, "value": %s}' % p for p in ((0.1, 10), (0.2, 20), (0.4, 40), (0.6, 60), (0.8, 80), (0.9, 90))) + "]"
QUOTES = "https://quotes.example.com/ANT"
PAGE = "ANT history\nDate | Low | Close\nNov 25, 2026 | 73.85 | 81.91\nDec 04, 2026 | 115.20 | 118.40\nLowest low since listing: 73.85"
WRONG = f"The stock hit a low of 73.85 and traded even lower, falling below $65. Source: {QUOTES}"
FALSE_YES = dict(action="report", current_value="below 65", as_of="2026-12-04", source_url=QUOTES, quote="falling below $65", already_happened="yes", summary="It already fell.")
TRUE_NO = dict(action="report", current_value="73.85", as_of="2026-12-04", source_url=QUOTES, quote="Lowest low since listing: 73.85", already_happened="no", summary="Never below 65.")
TODAY = date(2026, 12, 30)


def ask(**kw):
    return json.dumps(kw)


def binary(name="b"):
    return BinaryQuestion(question_text=name, page_url=name, **TIME)


def number(name="n"):
    return NumericQuestion(question_text=name, page_url=name, upper_bound=100, lower_bound=0, open_upper_bound=False, open_lower_bound=False, zero_point=None, cdf_size=201, **TIME)


class Base(unittest.TestCase):
    def play(self, script, question=None, today=0.0, cost=0.01, page=None, clock=None):
        """script：研究員每一步的回覆；用完就一直重複最後一個。例外物件會被丟出來。"""
        self.addCleanup(xb.use, xb.gate())
        gate = xb.Gate(read_bill=lambda: dict(usage_daily=today, limit=5, limit_remaining=5 - today, limit_reset="daily"))
        xb.use(gate)
        self.sent, self.votes, self.left_for_vote, steps = [], [], [], []
        self.held = xm.max_call_usd(BRAIN, 0)

        async def fake(**kw):
            asked, price = str(kw["messages"]), cost
            if isinstance(cost, dict):
                price = cost["search"] if kw["model"] == SEARCH else cost["step"] if kw["messages"][0]["role"] == "system" else 0.01
            self.sent.append(kw["model"])
            if kw["model"] == BRAIN and kw["messages"][0]["role"] == "system":
                steps.append(asked)
                reply = script[min(len(steps), len(script)) - 1]
                if isinstance(reply, Exception):
                    raise reply
            elif kw["model"] == BRAIN:
                self.votes.append(asked)
                self.left_for_vote.append(xb.wallet().left + self.held)
                reply = "reason\nProbability: 60%"
            elif kw["model"] == SEARCH:
                reply = WRONG
            else:
                reply = PERCENTILES if "percentile" in asked.lower() else '{"prediction_in_decimal": 0.6}'
            return ModelResponse(choices=[Choices(message=Message(content=reply))], usage=Usage(prompt_tokens=100, completion_tokens=100, total_tokens=200, cost=price))

        def read(url):
            if url != QUOTES:
                raise ValueError("404")
            return PAGE

        self.steps, real = steps, xa.investigate

        async def investigate(*args, **kw):
            return await real(*args, page=page or read, **({"clock": clock} if clock else {}), **kw)

        sleep = asyncio.sleep

        async def quick(seconds, *args):
            return await sleep(0, *args)

        env = {"XIAOWANG_MODEL": "researcher", "XIAOWANG_LENS": "", "XIAOWANG_MARKET_FIRST": "", "XIAOWANG_DAILY_USD": ""}
        with patch.dict(os.environ, env), patch.object(xa, "investigate", investigate), patch("forecasting_tools.ai_models.general_llm.acompletion", fake), patch("asyncio.sleep", new=quick):
            from main import FallTemplateBot2026

            bot = FallTemplateBot2026(predictions_per_research_report=xm.votes(), publish_reports_to_metaculus=False, llms={**FallTemplateBot2026._llm_config_defaults(), "researcher": SEARCH, "parser": MINI, "summarizer": MINI})
            self.assertEqual(bot.get_llm("default", "llm").model, BRAIN)
            from forecasting_tools import GeneralLlm

            bot._llms["researcher"] = GeneralLlm(model=SEARCH, extra_body={"tools": [{"type": "openrouter:web_search"}]})
            questions = question if isinstance(question, list) else [question or binary()]

            async def run():
                return await asyncio.gather(*(bot.forecast_question(q, return_exceptions=True) for q in questions))

            reports = asyncio.run(run())
        self.assertAlmostEqual(gate.reserved, 0)
        self.gate = gate
        return reports if isinstance(question, list) else reports[0]

    def answered(self, report):
        self.assertFalse(isinstance(report, BaseException), report)


class WholeQuestionTests(Base):
    def test_false_already_happened_is_sent_back_and_corrected(self):
        """Anthropic 股價那題：搜尋摘要說已跌破，打開原文才發現沒有。"""
        self.answered(self.play([ask(action="search", query="ANT low"), json.dumps(FALSE_YES), ask(action="open", url=QUOTES, find="lowest"), json.dumps(TRUE_NO)]))
        self.assertIn("REPORT RETURNED", self.steps[2])
        self.assertIn("a search summary is not proof", self.steps[2])
        self.assertIn("Checked by program", self.votes[0])
        self.assertIn("already_happened: no", self.votes[0])
        self.assertNotIn("falling below", self.votes[0])

    def test_stubborn_false_claim_reaches_the_vote_with_a_warning(self):
        self.answered(self.play([ask(action="search", query="ANT low"), json.dumps(FALSE_YES)]))
        self.assertEqual(len(self.steps), 4)  # 查一次、交三次（退回兩次）
        self.assertIn("NOT VERIFIED", self.votes[0])

    def test_steps_stop_even_if_it_never_reports(self):
        self.answered(self.play([ask(action="calculate", code=f"{n}+1") for n in range(50)]))
        self.assertLessEqual(len(self.steps), xa.MAX_STEPS)

    def test_clock_stops_it(self):
        ticks = iter(range(0, 100000, 100))
        self.answered(self.play([ask(action="search", query="a"), ask(action="search", query="b"), ask(action="search", query="c")], clock=lambda: next(ticks)))
        self.assertLessEqual(len(self.steps), 4)

    def test_money_for_the_vote_is_never_touched(self):
        """每一步都收很貴：研究要停，但一定還答得出來，而且不超過整題上限。"""
        self.answered(self.play([ask(action="search", query=str(n)) for n in range(50)], cost=0.08))
        self.assertGreaterEqual(len(self.votes), 1)
        self.assertLess(self.gate.booked, 0.30 + 0.12 + 0.15 + 0.1)

    def test_dear_steps_on_a_tight_day_still_leave_the_vote_money(self):
        tight = 4 - (xm.max_call_usd(BRAIN) + xb.SIDE_USD + 0.16)
        for step, search in ((0.01, 0.05), (0.02, 0.13), (0.03, 0.03), (0.03, 0.13)):  # 都不超過各自先扣的最高價
            cost = {"step": step, "search": search}
            report = self.play([ask(action="search", query=str(n)) for n in range(50)], today=tight, cost=cost)
            self.answered(report)
            self.assertGreaterEqual(self.left_for_vote[0], xm.max_call_usd(BRAIN) - 0.001, cost)

    def test_broken_model_or_garbage_falls_back_to_the_old_research(self):
        for script in ([TimeoutError()], ["I will not use JSON"]):
            self.answered(self.play(script))
            self.assertEqual(self.sent.count(SEARCH), 1)
            self.assertIn("falling below", self.votes[0])  # 原本的查法接手

    def test_little_money_skips_the_researcher_and_none_skips_the_question(self):
        base = xm.max_call_usd(BRAIN) + xb.SIDE_USD
        for left, steps, ok in ((4.0, True, True), (base + 0.151, True, True), (base + 0.149, False, True), (base - 0.001, False, False)):
            report = self.play([json.dumps(TRUE_NO)], today=4 - left)
            self.assertEqual((left, bool(self.steps), not isinstance(report, BaseException)), (left, steps, ok))

    def test_numbers_get_two_votes_from_one_investigation(self):
        self.answered(self.play([ask(action="open", url=QUOTES), json.dumps(TRUE_NO)], question=number()))
        self.assertEqual((len(self.steps), len(self.votes)), (2, 2))

    def test_questions_do_not_share_notes(self):
        for report in self.play([ask(action="open", url=QUOTES), json.dumps(TRUE_NO), ask(action="search", query="x"), json.dumps(FALSE_YES)], question=[binary("first"), binary("second")]):
            self.answered(report)
        self.assertIn("Checked by program", self.votes[0])
        self.assertIn("NOT VERIFIED", self.votes[1])

    def test_day_never_passes_the_limit(self):
        questions = [binary(str(n)) for n in range(40)]
        reports = self.play([ask(action="search", query="q"), json.dumps(FALSE_YES)] * 200, question=questions, cost=0.03)
        self.assertLessEqual(self.gate.booked, 4.0)
        self.assertTrue(any(isinstance(r, BaseException) for r in reports))

    def test_no_new_question_when_the_job_is_about_to_be_cut(self):
        with patch.object(xm, "_began", xm.time.monotonic() - xm.LAST_START_SECONDS - 1):
            self.assertIsInstance(self.play([json.dumps(TRUE_NO)]), BaseException)
        self.assertEqual((self.sent, self.gate.booked), ([], 0.0))

    def test_every_step_and_return_is_written_down(self):
        with self.assertLogs("xiaowang_agent", "INFO") as log:
            self.play([ask(action="search", query="ANT low"), json.dumps(FALSE_YES), ask(action="open", url=QUOTES), json.dumps(TRUE_NO)])
        text = "\n".join(log.output)
        for words in ("第 1 步", "核對不過，退回", "第 4 步", "核對通過", "研究員交出的報告"):
            self.assertIn(words, text)

    def test_off_means_untouched(self):
        with patch.dict(os.environ, {"XIAOWANG_MODEL": ""}):
            self.assertIsNone(asyncio.run(xm.research(binary(), None, 5)))
            self.assertEqual(xm.votes(), 5)


class CheckTests(unittest.TestCase):
    def check(self, pages=None, searches=(), **changes):
        return xa.problems({**TRUE_NO, **changes}, {QUOTES: PAGE} if pages is None else pages, list(searches), TODAY)

    def test_good_reports_pass(self):
        self.assertEqual(self.check(), [])
        self.assertEqual(self.check(quote="lowest  LOW since listing: 73.85"), [])
        self.assertEqual(self.check(source_url="https://www.quotes.example.com/ANT/"), [])
        self.assertEqual(self.check(pages={QUOTES: "Total: 11,250 people"}, current_value="11250", quote="Total: 11,250 people"), [])
        self.assertEqual(self.check(pages={}, searches=[WRONG], current_value="73.85", quote="hit a low of 73.85"), [])

    def test_bad_reports_are_caught(self):
        for changes in (dict(quote="Lowest low since listing: 63.85"), dict(quote="It never traded under 73.85 at all"), dict(current_value="63.85"), dict(current_value="3.85"), dict(current_value="73.8"),
                        dict(source_url="https://other.example.com"), dict(source_url=""), dict(as_of="2027-03-01"), dict(as_of="recently"),
                        dict(current_value="unknown"), dict(current_value=""), dict(quote=""), dict(already_happened="maybe"),
                        dict(pages={}, searches=[WRONG], quote="falling below $65", current_value="65", already_happened="yes")):
            self.assertTrue(self.check(**changes), changes)

    def test_find_shows_the_right_part(self):
        self.assertIn("NEEDLE", xa._window("x" * 50000 + "NEEDLE" + "y" * 50000, "needle"))
        self.assertLess(len(xa._window("ab " * 50000, "ab")), xa.PAGE_CHARS + 200)


class CalculateTests(unittest.TestCase):
    def test_sums(self):
        self.assertEqual(xa.calculate("x=[1,2,3,6]\nmean(x)"), "3.0")
        self.assertEqual(xa.calculate("round(normal_cdf(65, 100, 10), 4)"), "0.0002")
        self.assertIn("'10%': 12", xa.calculate(f"after({list(range(12))}, 1)"))

    def test_everything_else_is_refused(self):
        for code in ("__import__('os').environ", "open('/etc/passwd')", "(1).__class__", "[x for x in [1]]", "9**9**9**9", "[0]*10**9", "'a'*9",
                     "import os", "while 1: pass", "lambda: 1", "after([1,2,3],1)", "max=1\nmax([1])()", "1/0", "sum=__builtins__"):
            with self.subTest(code), self.assertRaises(Exception):
                xa.calculate(code)


class PageTests(unittest.TestCase):
    def test_only_public_pages(self):
        def where(host, port, **kw):
            return [(None, None, None, "", ({"inside.example.com": "10.0.0.5", "meta.example.com": "169.254.169.254"}.get(host, host if host[0].isdigit() else "8.8.8.8"), port))]

        with patch.object(socket, "getaddrinfo", where):
            xa._public("https://example.com/a")
            for url in ("http://127.0.0.1/", "http://inside.example.com/", "http://meta.example.com/", "file:///etc/passwd", "https://example.com:8080/",
                        "https://a:b@example.com/", "https://www.metaculus.com/questions/1", "ftp://example.com", "nonsense"):
                with self.subTest(url), self.assertRaises(ValueError):
                    xa._public(url)

    def test_redirect_into_the_inside_is_refused(self):
        class Reply:
            is_redirect, headers = True, {"Location": "http://10.0.0.5/secret"}
            __enter__ = lambda self: self
            __exit__ = lambda *a: None

        with patch.object(socket, "getaddrinfo", lambda host, port, **kw: [(0, 0, 0, "", (host if host[0].isdigit() else "8.8.8.8", port))]), patch.object(xa.requests, "get", lambda *a, **k: Reply()):
            with self.assertRaises(ValueError):
                xa._get("https://example.com/", polite=False)

    def test_reads_tables_and_refuses_binaries(self):
        pages = {"html": (b"<html><script>bad()</script><table><tr><td>Low</td><td>73.85</td></tr></table></html>", "text/html; charset=utf-8"), "pdf": (b"%PDF-1.7", "application/pdf")}
        with patch.object(xa, "_get", lambda url, polite=True: (url, pages[url][1], pages[url][0])):
            self.assertEqual(xa.read_page("html"), "| Low | 73.85")
            with self.assertRaises(ValueError):
                xa.read_page("pdf")

    def test_robots_are_respected(self):
        with patch.object(xa, "_get", lambda url, polite=True: (url, "text/plain", b"User-agent: *\nDisallow: /private")):
            self.assertFalse(xa._allowed("https://example.com/private/a"))
            self.assertTrue(xa._allowed("https://example.com/open"))


if __name__ == "__main__":
    unittest.main()
