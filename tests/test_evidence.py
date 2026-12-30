"""起點核對第二版：真實日報原文、ChatGPT 第 32 份的反例，以及「關閉時完全不變」。"""
import asyncio
import hashlib
import json
import os
import tempfile
import unittest
from datetime import date, datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

os.environ.setdefault("OPENROUTER_API_KEY", "test")
os.environ.setdefault("METACULUS_TOKEN", "test")

from forecasting_tools import BinaryQuestion
from litellm import Choices, Message, ModelResponse, Usage

import xiaowang_climate as xc
import xiaowang_evidence as xe

REAL = Path(__file__).parent / "climate"
URL = "https://mesonet.agron.iastate.edu/wx/afos/p.php?pil=CLIMSP"


def msp(day="DECEMBER 29 2022", sent="116 AM CST FRI DEC 30 2022", stamp="300716", snow="0.4", depth="8"):
    """依存檔網頁數字重組的格式樣本，不是原文。"""
    return f"""000
CDUS43 KMPX {stamp}
CLIMSP

CLIMATE REPORT
NATIONAL WEATHER SERVICE TWIN CITIES MN
{sent}

...THE MINNEAPOLIS CLIMATE SUMMARY FOR {day}...

WEATHER ITEM   OBSERVED TIME   RECORD YEAR NORMAL DEPARTURE LAST
SNOWFALL (IN)
  YESTERDAY        {snow}          6.0  1982   0.4    0.0      0.0
  MONTH TO DATE   19.8                      10.0    9.8     20.0
  SNOW DEPTH       {depth}

DEGREE DAYS
"""


A = msp()
B = msp("DECEMBER 5 2023", "116 AM CST WED DEC 6 2023", "060716", "0.3", "1")
SPEC = xe.Spec("CLIMSP", "KMPX", "snow_depth", ">=", "1", date(2022, 12, 1))
NOW = datetime(2022, 12, 30, 8, tzinfo=timezone.utc)


class ClimateTests(unittest.TestCase):
    def real(self, name):
        return xc.parse((REAL / f"{name}.txt").read_bytes().decode("ascii", errors="replace"))

    def test_real_bulletins(self):
        got = self.real("CLICVG_colon")
        self.assertEqual((got.product, got.office, str(got.day), got.snowfall, got.snow_depth, got.partial), ("CLICVG", "KILN", "2021-02-04", "T", "1", False))
        self.assertEqual(self.real("CLIEKA").snowfall, "MM")
        self.assertTrue(self.real("CLIALO").partial)
        self.assertLess(self.real("CLICVG_older").issued, self.real("CLICVG_newer").issued)

    def test_two_history_days_keep_their_own_fields(self):
        self.assertEqual([(r.snowfall, r.snow_depth) for r in map(xc.parse, (A, B))], [("0.4", "8"), ("0.3", "1")])
        self.assertEqual(xc.parse(A).issued, datetime(2022, 12, 30, 7, 16, tzinfo=timezone.utc))

    def test_swapped_fields_are_refused(self):
        for bad in (msp(snow="8", depth="0.4"), msp(snow="1", depth="0.3"), msp(depth="0.4"), msp(snow="8")):
            with self.assertRaisesRegex(xc.BadBulletin, "可能拿錯欄位"):
                xc.parse(bad)

    def test_damaged_bulletins_are_refused(self):
        damage = {
            "報頭時間": msp(stamp="300316"),
            "TODAY": msp(day="DECEMBER 28 2022"),
            "時區": msp(sent="116 AM XYZ FRI DEC 30 2022"),
            "觀測欄是空的": A.replace("  YESTERDAY        0.4", "  YESTERDAY           "),
            "積雪列": A.replace("SNOW DEPTH", "SNOW DEEP"),
            "報頭：找到 2": A + B,
            "降雪段": A.replace("SNOWFALL (IN)", "RAINFALL (IN)"),
        }
        for why, raw in damage.items():
            with self.assertRaisesRegex(xc.BadBulletin, why):
                xc.parse(raw)


class CardTests(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.folder, self.manifest = Path(root.name) / "raw", Path(root.name) / "list.json"
        self.folder.mkdir()
        self.entries = {}

    def put(self, raw, name="a.txt", url=URL, retrieved="2022-12-30T07:20:00+00:00", listed=True):
        (self.folder / name).write_bytes(raw.encode())
        if listed:
            self.entries[hashlib.sha256(raw.encode()).hexdigest()] = dict(url=url, retrieved=retrieved)
        self.manifest.write_text(json.dumps(self.entries))

    def env(self, flag="1", manifest=None):
        return patch.dict(os.environ, {"XIAOWANG_EVIDENCE": flag, "XIAOWANG_EVIDENCE_DIR": str(self.folder), "XIAOWANG_EVIDENCE_MANIFEST": str(manifest or self.manifest), "XIAOWANG_MODEL": "", "XIAOWANG_LENS": "", "XIAOWANG_MARKET_FIRST": ""})

    def attach(self, spec=SPEC, now=NOW, post=47098, **env):
        with self.env(**env), patch.dict(xe.SPECS, {47098: spec}):
            return xe.attach(SimpleNamespace(id_of_post=post), "r", now)

    def test_right_data_is_kept(self):
        self.put(A)
        text = self.attach()
        for part in ("on the ground (a level at one moment, NOT new snow): 8 inch", "NOT depth on the ground): 0.4 inch", "alone this was: yes", "nothing about later dates"):
            self.assertIn(part, text)
        for claim in ("erified", "record is what"):
            self.assertNotIn(claim, text)
        self.assertIn("alone this was: no", self.attach(xe.Spec("CLIMSP", "KMPX", "snowfall", ">=", "1", date(2022, 12, 1))))

    def test_changed_number_is_refused(self):
        self.put(A)
        self.put(A.replace("DEPTH       8", "DEPTH       0"), listed=False)
        with self.assertLogs("xiaowang_evidence", "WARNING") as log:
            self.assertEqual(self.attach(), "r")
        self.assertIn("內容可能被改過", log.output[0])

    def test_untrusted_source_list_is_refused(self):
        for url in ("https://example.invalid/report", "https://forecast.weather.gov.evil.test/x", "http://forecast.weather.gov/x", ""):
            self.put(A, url=url)
            self.assertEqual(self.attach(), "r")
        self.put(A)
        inside = self.folder / "list.json"
        inside.write_text(self.manifest.read_text())
        self.assertEqual(self.attach(manifest=inside), "r")

    def test_files_cannot_change_the_question(self):
        """第一版的資料包（自帶門檻、截止時間、數字）現在一律沒有作用。"""
        (self.folder / "47098.json").write_text(json.dumps(dict(spec=dict(level=75), rows=[dict(value=64)])))
        self.put(A)
        self.assertIn(">= 1 inch", self.attach())
        self.assertEqual(self.attach(post=46831), "r")  # 股價沒有原文讀法，不出卡

    def test_nothing_after_the_forecast_time(self):
        self.put(A)
        self.put(B, "b.txt", retrieved="2023-12-06T07:20:00+00:00")
        self.assertIn("2022-12-29", self.attach())
        self.assertEqual(self.attach(now=datetime(2022, 12, 30, 7, 10, tzinfo=timezone.utc)), "r")
        self.assertEqual(self.attach(now=datetime(2022, 12, 30, 7, 18, tzinfo=timezone.utc)), "r")
        self.assertIn("2023-12-05", self.attach(now=datetime(2023, 12, 7, tzinfo=timezone.utc)))
        self.put(A, retrieved="2022-12-30T07:00:00+00:00")
        self.assertEqual(self.attach(), "r")

    def test_real_correction_uses_the_latest_before_the_forecast(self):
        spec = xe.Spec("CLICVG", "KILN", "snow_depth", ">=", "1", date(2020, 4, 1))
        raws = [(REAL / f"CLICVG_{n}.txt").read_bytes() for n in ("older", "newer")]
        times = ("2020-04-23T05:47:00+00:00", "2020-04-23T05:51:00+00:00")
        for order in (raws, raws[::-1]):  # 檔名順序不影響結果
            for name, raw in zip(("a.txt", "b.txt"), order):
                (self.folder / name).write_bytes(raw)
            self.manifest.write_text(json.dumps({hashlib.sha256(r).hexdigest(): dict(url=URL, retrieved=t) for r, t in zip(raws, times)}))
            self.assertIn("issued 2020-04-23 05:50 UTC", self.attach(spec, datetime(2020, 4, 23, 6, tzinfo=timezone.utc)))
            self.assertIn("issued 2020-04-23 05:46 UTC", self.attach(spec, datetime(2020, 4, 23, 5, 49, tzinfo=timezone.utc)))

    def test_partial_day_and_wrong_station_give_no_card(self):
        raw = (REAL / "CLIALO.txt").read_bytes()
        (self.folder / "x.txt").write_bytes(raw)
        self.manifest.write_text(json.dumps({hashlib.sha256(raw).hexdigest(): dict(url=URL, retrieved="2014-01-03T23:30:00+00:00")}))
        late = datetime(2014, 1, 5, tzinfo=timezone.utc)
        self.assertEqual(self.attach(xe.Spec("CLIALO", "KDMX", "snow_depth", ">=", "1", date(2014, 1, 1)), late), "r")
        self.assertEqual(self.attach(SPEC, late), "r")

    def test_trace_and_missing_are_not_zero(self):
        cases = [("T", "snow_depth", ">=", "1", "no"), ("T", "snowfall", ">", "0", "unknown (trace)"), ("T", "snowfall", "<", "0.1", "yes"), ("MM", "snow_depth", ">=", "1", "unknown (missing)"), ("1", "snow_depth", ">", "1", "no"), ("1", "snow_depth", ">=", "1", "yes")]
        for *given, expected in cases:
            self.assertEqual(xe._compare(*given), expected)

    def test_no_question_is_registered_yet(self):
        self.assertEqual(xe.SPECS, {})

    def test_off_does_not_even_look_at_files(self):
        self.put(A)
        for flag in ("", "0", "true"):
            with patch.object(xe, "Path", side_effect=AssertionError("不該看檔案")):
                self.assertEqual(self.attach(flag=flag), "r")

    def run_bot(self, flag, bypass=False):
        """整隻小王用假回應跑一題，記下每一次送出去的完整內容。"""
        from main import FallTemplateBot2026

        self.put(A)
        sent = []

        async def fake(**kw):
            sent.append(json.dumps({k: kw[k] for k in ("model", "messages")}, sort_keys=True, default=str))
            text = '{"prediction_in_decimal": 0.6}' if "4o-mini" in kw["model"] else "理由\nProbability: 60%"
            return ModelResponse(choices=[Choices(message=Message(content=text))], usage=Usage(prompt_tokens=1, completion_tokens=1, total_tokens=2))

        question = BinaryQuestion(question_text="Will snow depth be at least 1 inch?", id_of_post=47098, page_url="u", background_info="", resolution_criteria="", fine_print="", close_time=datetime(2027, 1, 1), scheduled_resolution_time=datetime(2027, 1, 1))
        skip = patch.object(xe, "attach", lambda q, r: r) if bypass else patch.object(xe, "attach", xe.attach)
        with self.env(flag), patch.dict(xe.SPECS, {47098: SPEC}), skip, patch("forecasting_tools.ai_models.general_llm.acompletion", fake):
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
        self.assertEqual(sum("snow depth on the ground" in s for s in off), 0)
        self.assertEqual(sum("snow depth on the ground" in s for s in on if '"openrouter/openai/gpt-4o"' in s), 5)  # 五票都看得到


class SeriesTests(unittest.TestCase):
    """數列格式檢查（離線工具）：對應第 32 份的交易日、時區、拆股反例。"""

    SPEC = dict(symbol="X", unit="USD", session="regular", basis="same", metric="intraday", op="<", level=65, mode="touch", cutoff="2026-12-09T09:00:00Z")

    def row(self, day, low=66, high=74, close=70, **extra):
        return {**dict(date=day, available=day + "T22:00:00Z", symbol="X", unit="USD", session="regular", basis="same", source="s", final=True, low=low, high=high, close=close), **extra}

    def check(self, expected, *rows, **spec):
        result = xe.verify({**self.SPEC, **spec}, [r["date"] for r in rows], list(rows))
        self.assertEqual(result.get("reason", len(result.get("hits", []))), expected)
        return result

    def test_calendar(self):
        r = self.row
        self.check(0, r("2026-11-25"), r("2026-11-27"))
        for days in (["2026-11-24", "2026-11-27"], ["2026-11-26"], ["2026-12-05"], ["2025-12-05"], ["2026-12-08", "2026-12-07"]):
            self.check("calendar", *map(r, days))

    def test_same_moment_in_any_zone(self):
        early = self.row("2026-12-07", available="2026-12-07T18:30:00Z")
        for cutoff in ("2026-12-07T19:00:00Z", "2026-12-08T03:00:00+08:00", "2026-12-09T00:00:00Z"):
            self.check("as-of", early, cutoff=cutoff)
        self.check(0, self.row("2026-12-07", available="2026-12-07T21:15:00Z"), cutoff="2026-12-07T22:00:00Z")
        self.check("as-of", self.row("2026-11-27", available="2026-11-27T17:59:00Z"))
        self.check(0, self.row("2026-11-27", available="2026-11-27T18:15:00Z"))

    def test_splits_need_the_same_scale(self):
        a, b = self.row("2026-12-04", 90, 90, 90), self.row("2026-12-07", 60, 60, 60)
        self.check("split", a, {**b, "split_ratio": "3:2"})
        self.check("split", a, {**b, "jump_explained": "false"})
        self.check("jump", self.row("2026-12-04", 100, 100, 100), self.row("2026-12-07", 50, 50, 50))

    def test_boundaries_and_end(self):
        days = [str(date(2026, 10, d)) for d in range(1, 31) if xe.is_session(date(2026, 10, d))]
        flat = [self.row(d, 65, 65, 65) for d in days]
        for op, expected in ((">", 0), ("<", 0), (">=", len(days)), ("<=", len(days))):
            self.check(expected, *flat, op=op, metric="close")
        end = self.check(0, self.row("2026-12-04", 64, 64, 64), self.row("2026-12-07"), mode="end", metric="close")
        self.assertIn("Last observed date 2026-12-07 only", xe.card(end))

    def test_daily_value_needs_its_source_field(self):
        spec = dict(metric="daily_value", basis="SNOW DEPTH", unit="in", op=">=", level=1)
        row = self.row("2026-12-05", basis="SNOW DEPTH", unit="in", value="8", available="2026-12-06T07:16:00Z")
        self.check(1, {**row, "source_field": "SNOW DEPTH"}, **spec)
        self.check("source-field", {**row, "source_field": "SNOWFALL"}, **spec)
        self.check("source-field", row, **spec)


if __name__ == "__main__":
    unittest.main()
