"""市場優先的離線測試：不連網、不花錢。"""
import os
import sys
from datetime import date
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import xiaowang_market as xm  # noqa: E402

今天 = date(2026, 12, 3)
好 = "MARKET | Kalshi | 77 | 2026-12-03 | same_terms=yes | https://kalshi.com/markets/kxfeddecision/x/kxfeddecision-26dec"


def 開(v="1"):
    return mock.patch.dict(os.environ, {"XIAOWANG_MARKET_FIRST": v})


def test_沒開時完全不變():
    with 開(""):
        assert xm.add_research("提示") == "提示"
        assert xm.apply(0.22, 好, 今天) == (0.22, None)


def test_開了研究提示多一段市場檢查():
    with 開():
        out = xm.add_research("提示")
        assert out.startswith("提示") and "MARKET |" in out and "Metaculus" in out


def test_有合格市場價就照抄():
    with 開():
        p, note = xm.apply(0.22, "news...\n" + 好, 今天)
        assert abs(p - 0.77) < 1e-9 and "kalshi 77%" in note and "模型原本 22%" in note


def test_沒找到就用模型():
    with 開():
        p, note = xm.apply(0.22, "MARKET | none", 今天)
        assert p == 0.22 and "使用模型機率" in note


def test_條件不同不照抄():
    with 開():
        assert xm.apply(0.22, 好.replace("same_terms=yes", "same_terms=no"), 今天)[0] == 0.22


def test_網址不是該平台不照抄():
    with 開():
        假 = 好.replace("https://kalshi.com", "https://kalshi.com.evil.example")
        assert xm.apply(0.22, 假, 今天)[0] == 0.22


def test_Metaculus不算市場():
    with 開():
        mq = "MARKET | Metaculus | 80 | 2026-12-03 | same_terms=yes | https://www.metaculus.com/questions/1/"
        assert xm.apply(0.22, mq, 今天)[0] == 0.22


def test_太舊的價不照抄():
    with 開():
        assert xm.apply(0.22, 好.replace("2026-12-03", "2026-11-20"), 今天)[0] == 0.22


def test_未來日期不照抄():
    with 開():
        assert xm.apply(0.22, 好.replace("2026-12-03", "2026-12-09"), 今天)[0] == 0.22


def test_兩個市場一致取中位數():
    with 開():
        two = 好 + "\nMARKET | Polymarket | 83 | 2026-12-02 | same_terms=yes | https://polymarket.com/event/fed-dec"
        p, note = xm.apply(0.22, two, 今天)
        assert abs(p - 0.80) < 1e-9 and "polymarket" in note


def test_兩個市場矛盾就不照抄():
    with 開():
        two = 好 + "\nMARKET | Manifold | 40 | 2026-12-03 | same_terms=yes | https://manifold.markets/x/fed"
        p, note = xm.apply(0.22, two, 今天)
        assert p == 0.22 and "互相矛盾" in note


def test_極端價格被夾住():
    with 開():
        assert xm.apply(0.5, 好.replace("| 77 |", "| 100 |"), 今天)[0] == 0.98
        assert xm.apply(0.5, 好.replace("| 77 |", "| 0 |"), 今天)[0] == 0.02


def test_價格超過百分之百不收():
    with 開():
        assert xm.apply(0.5, 好.replace("| 77 |", "| 140 |"), 今天)[0] == 0.5


def test_子網域可以():
    with 開():
        sub = 好.replace("https://kalshi.com", "https://www.kalshi.com")
        assert xm.apply(0.22, sub, 今天)[0] == 0.77


# ══ 接上主程式的整合測試 ══
import unittest  # noqa: E402
from unittest.mock import AsyncMock, patch  # noqa: E402


class 主程式整合(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        from main import BinaryPrediction, BinaryQuestion, FallTemplateBot2026
        self.bot = FallTemplateBot2026(publish_reports_to_metaculus=False)
        self.q = BinaryQuestion(question_text="Will the Fed hike in December?")
        model = self.enterContext(patch.object(self.bot, "get_llm")).return_value
        model.invoke = AsyncMock(return_value="reasons\nProbability: 22%")
        parser = self.enterContext(patch("main.structure_output"))
        parser.return_value = BinaryPrediction(prediction_in_decimal=0.22)

    async def test_開關關著交模型機率(self):
        with 開(""):
            r = await self.bot._run_forecast_on_binary(self.q, 好.replace("2026-12-03", date.today().isoformat()))
        self.assertAlmostEqual(r.prediction_value, 0.22)
        self.assertNotIn("市場優先", r.reasoning)

    async def test_開關開著照抄市場並寫進理由(self):
        with 開():
            r = await self.bot._run_forecast_on_binary(self.q, 好.replace("2026-12-03", date.today().isoformat()))
        self.assertAlmostEqual(r.prediction_value, 0.77)
        self.assertIn("照抄同題市場價", r.reasoning)

    async def test_研究提示開關(self):
        with 開():
            on = self.bot._get_research_prompt(self.q, "openrouter/google/gemini-3.5-flash-lite")
        with 開(""):
            off = self.bot._get_research_prompt(self.q, "openrouter/google/gemini-3.5-flash-lite")
        self.assertIn("MARKET |", on)
        self.assertNotIn("MARKET |", off)
