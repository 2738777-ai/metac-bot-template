"""起點核對驗收：ChatGPT 第 30 份的案例、Gemini 的邊界清單、真實舊題 46831，以及「關閉時完全不變」。"""
import asyncio
import json
import os
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

os.environ.setdefault("OPENROUTER_API_KEY", "test")
os.environ.setdefault("METACULUS_TOKEN", "test")

from forecasting_tools import BinaryQuestion
from litellm import Choices, Message, ModelResponse, Usage

import xiaowang_evidence as xe

# 上市到作答前 13 個交易日：（收盤，盤中最低）
ANT = {'2026-11-19': (97.17, 92.72), '2026-11-20': (88.91, 83.05), '2026-11-23': (87.64, 84.61), '2026-11-24': (81.91, 75.61), '2026-11-25': (82.79, 73.85), '2026-11-27': (91.88, 84.51), '2026-11-30': (106.45, 95.66), '2026-12-01': (110.76, 101.4), '2026-12-02': (111.78, 106.31), '2026-12-03': (121.04, 115.5), '2026-12-04': (126, 111.52), '2026-12-07': (115.68, 113.73), '2026-12-08': (116.8, 110.48)}
SPEC = dict(symbol="FIXTURE", unit="USD", session="regular", basis="same", metric="intraday", op="<", level=65, mode="touch", cutoff="2026-12-09T09:00:00+00:00")
DAYS = ["2026-12-04", "2026-12-07", "2026-12-08"]


def row(day, low=66, high=74, close=70, **extra):
    return dict(date=day, available=day + "T22:00:00+00:00", symbol="FIXTURE", unit="USD", session="regular", basis="same", source="test", final=True, low=low, high=high, close=close, **extra)


def flat(count, value):
    days = [f"2026-{10 + i // 28:02d}-{i % 28 + 1:02d}" for i in range(count)]
    return days, [dict(row(d), low=value, high=value, close=value) for d in days]


def ant_pack():
    rows = [dict(row(d), symbol="ANT", basis="regular-session USD, unadjusted", source="finance.yahoo.com/quote/ANT/history", low=low, close=close) for d, (close, low) in ANT.items()]
    for r in rows:
        r.pop("high")
    spec = {**SPEC, "symbol": "ANT", "basis": "regular-session USD, unadjusted"}
    return dict(spec=spec, sessions=list(ANT), rows=rows)


class VerifyTests(unittest.TestCase):
    def check(self, rows, expected, days=DAYS, **spec):
        result = xe.verify({**SPEC, **spec}, days, rows)
        if isinstance(expected, str):
            self.assertEqual(result, {"status": "withheld", "reason": expected})
        else:
            self.assertEqual(result["status"], "observed", result)
            self.assertEqual(len(result["hits"]), expected)
        return result

    def edit(self, **change):
        rows = [row(d) for d in DAYS]
        rows[1].update(change)
        return rows

    def test_calendar_problems_are_withheld(self):
        rows = self.edit()
        for bad in (rows[::2], rows + [rows[-1]], [rows[0], rows[0], rows[2]], rows[::-1], []):
            self.check(bad, "date-list")
        self.check(rows + [rows[-1]], "calendar", days=DAYS + [DAYS[-1]])
        self.check([], "calendar", days=[])
        self.check([row("2026-05-01"), row("2026-05-20")], "gap", days=["2026-05-01", "2026-05-20"])

    def test_different_rulers_are_withheld(self):
        self.check(self.edit(unit="US cents", low=6400, high=7400, close=7000), "unit")
        self.check(self.edit(symbol="OTHER"), "symbol")
        self.check(self.edit(basis="adjusted"), "basis")
        self.check(self.edit(session="extended"), "session")
        self.check(self.edit(low=30, high=35, close=32), "jump")
        self.check(self.edit(low=6600, high=7400, close=7000), "jump")
        self.check(self.edit(low=30, high=35, close=32, jump_explained=True)[:2], 1, days=DAYS[:2])

    def test_untrusted_rows_are_withheld(self):
        self.check(self.edit(final=False), "provenance")
        self.check(self.edit(source=""), "provenance")
        self.check(self.edit(available=SPEC["cutoff"]), "as-of")
        self.check(self.edit(available="2026-12-07T15:00:00"), "invalid")
        self.check(self.edit(low=71), "close")
        self.check(self.edit(high=60), "range")
        for bad in (None, float("nan"), float("inf"), False, "x"):
            self.check(self.edit(low=bad), "invalid")

    def test_intraday_and_close_never_mix(self):
        rows = self.edit(low=64)
        self.check(rows, 1)
        self.check(rows, 0, metric="close")
        self.check([{k: v for k, v in r.items() if k != "low"} for r in rows], "missing-field")
        self.check(rows, "intraday-end", mode="end")

    def test_boundaries_follow_the_symbol(self):
        for op, expected in (("<", 0), ("<=", 1)):
            self.check(self.edit(low=65), expected, op=op)
        for op, expected in ((">", 0), (">=", 3)):
            self.check(self.edit(), expected, op=op, level=74)
        for op in ("?", None, "", "lt"):
            self.check(self.edit(), "spec", op=op)
        self.check(self.edit(), "invalid", level=None)

    def test_fifty_equal_days_strictly_above_is_zero(self):
        days, rows = flat(50, 65.0)
        for op, expected in ((">", 0), ("<", 0), (">=", 50), ("<=", 50)):
            self.check(rows, expected, days=days, op=op, metric="close", cutoff="2026-12-30T00:00:00+00:00")

    def test_decimals_are_compared_exactly(self):
        self.check(self.edit(low="64.9999999999"), 1)
        self.check(self.edit(low="65.0000000000"), 0)

    def test_opposite_directions_add_up(self):
        rows = [dict(row(d), low=v, high=v, close=v) for d, v in zip(DAYS, (6900, 7000, 7050))]
        count = {op: len(self.check(rows, n, op=op, level=7000, metric="close")["hits"]) for op, n in (("<", 1), (">=", 2), (">", 1), ("<=", 2))}
        self.assertEqual(count["<"] + count[">="], 3)
        self.assertEqual(count[">"] + count["<="], 3)

    def test_end_looks_only_at_the_last_day(self):
        self.check(self.edit(low=64, close=64), 0, mode="end", metric="close")
        self.check(self.edit(low=64, close=64), 1, metric="close")

    def test_real_question_46831(self):
        pack = ant_pack()
        result = xe.verify(**pack)
        self.assertEqual((result["value"], result["hits"], result["count"]), ("73.85", [], 13))
        self.assertEqual(result["skipped_weekdays"], ["2026-11-26"])  # 感恩節休市，照實列出
        closing = xe.verify({**pack["spec"], "metric": "close"}, pack["sessions"], pack["rows"])
        self.assertEqual(closing["value"], "81.91")
        text = xe.card(result)
        for part in ("intraday low", "73.85", "< 65 USD: none", "says nothing about later dates"):
            self.assertIn(part, text)


class SwitchTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        (self.folder / "46831.json").write_text(json.dumps(ant_pack()), encoding="utf-8")

    def env(self, flag):
        return patch.dict(os.environ, {"XIAOWANG_EVIDENCE": flag, "XIAOWANG_EVIDENCE_DIR": str(self.folder), "XIAOWANG_MODEL": "", "XIAOWANG_LENS": "", "XIAOWANG_MARKET_FIRST": ""})

    def test_off_does_not_even_look_at_files(self):
        for flag in ("", "0", "true", "yes"):
            with self.env(flag), patch.object(xe, "Path", side_effect=AssertionError("不該看檔案")):
                self.assertEqual(xe.attach(SimpleNamespace(id_of_post=46831), "r"), "r")

    def test_on_attaches_only_checked_records(self):
        (self.folder / "2.json").write_text("{壞掉", encoding="utf-8")
        broken = ant_pack()
        broken["rows"].pop()
        (self.folder / "3.json").write_text(json.dumps(broken), encoding="utf-8")
        with self.env("1"):
            self.assertIn("73.85", xe.attach(SimpleNamespace(id_of_post=46831), "r"))
            for post in (1, 2, 3, None, "../46831"):
                self.assertEqual(xe.attach(SimpleNamespace(id_of_post=post), "r"), "r")

    def run_bot(self, flag, bypass=False):
        """整隻小王用假回應跑一題，記下每一次送出去的完整內容。"""
        from main import FallTemplateBot2026

        sent = []

        async def fake(**kw):
            sent.append(json.dumps({k: kw[k] for k in ("model", "messages")}, sort_keys=True, default=str))
            text = '{"prediction_in_decimal": 0.6}' if "4o-mini" in kw["model"] else "理由\nProbability: 60%"
            return ModelResponse(choices=[Choices(message=Message(content=text))], usage=Usage(prompt_tokens=1, completion_tokens=1, total_tokens=2))

        question = BinaryQuestion(question_text="Will ANT fall below $65?", id_of_post=46831, page_url="u", background_info="", resolution_criteria="", fine_print="", close_time=datetime(2027, 1, 1), scheduled_resolution_time=datetime(2027, 1, 1))
        skip = patch.object(xe, "attach", lambda q, r: r) if bypass else patch.object(xe, "attach", xe.attach)
        with self.env(flag), skip, patch("forecasting_tools.ai_models.general_llm.acompletion", fake):
            mini = "openrouter/openai/gpt-4o-mini"
            bot = FallTemplateBot2026(predictions_per_research_report=5, publish_reports_to_metaculus=False, llms={"default": "openrouter/openai/gpt-4o", "researcher": "openrouter/google/gemini-3.5-flash-lite", "parser": mini, "summarizer": mini})
            report = asyncio.run(bot.forecast_question(question, return_exceptions=True))
        self.assertFalse(isinstance(report, BaseException), report)
        return sorted(sent), report.prediction

    def test_whole_bot_is_identical_when_off(self):
        self.assertEqual(self.run_bot(""), self.run_bot("", bypass=True))

    def test_on_adds_the_card_without_extra_calls(self):
        off, on = self.run_bot("")[0], self.run_bot("1")[0]
        self.assertEqual(len(off), len(on))
        self.assertEqual(sum("73.85" in s for s in off), 0)
        self.assertEqual(sum("73.85" in s for s in on if '"openrouter/openai/gpt-4o"' in s), 5)  # 五票都看得到


if __name__ == "__main__":
    unittest.main()
