"""市場優先 v2 的離線測試：不連網、不花錢。接口回應照三家的真實欄位格式做假資料。"""
import asyncio
import json
import os
import sys
import unittest
from pathlib import Path
from unittest import mock
from unittest.mock import AsyncMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import xiaowang_market as xm  # noqa: E402

假回應 = {
    "polymarket": {"events": [{"slug": "fed-decision-in-december", "title": "Fed decision in December?", "markets": [
        {"question": "Will the Fed increase rates by 25 bps after the December 2026 meeting?",
         "outcomePrices": "[\"0.84\", \"0.16\"]", "volumeNum": 120000, "closed": False, "endDate": "2026-12-09T00:00:00Z"},
        {"question": "Will the Fed cut rates after the December 2026 meeting?",
         "outcomePrices": "[\"0.5\", \"0.5\"]", "volumeNum": 0, "closed": False, "endDate": "2026-12-09T00:00:00Z"},
        {"question": "Closed old market", "outcomePrices": "[\"0.9\",\"0.1\"]", "volumeNum": 5, "closed": True},
        {"question": "Will the Fed pause in December 2026?", "outcomes": "[\"No\", \"Yes\"]",
         "outcomePrices": "[\"0.93\", \"0.07\"]", "volumeNum": 500, "closed": False, "endDate": "2026-12-09"},
        {"question": "Who wins the Fed chair race?", "outcomes": "[\"Warsh\", \"Hassett\"]",
         "outcomePrices": "[\"0.6\", \"0.4\"]", "volumeNum": 500, "closed": False},
    ]}]},
    "manifold": [
        {"question": "Will the Fed hike in December 2026?", "outcomeType": "BINARY", "probability": 0.80,
         "volume": 900, "isResolved": False, "closeTime": 1796860800000, "url": "https://manifold.markets/u/fed-hike-dec"},
        {"question": "Fed funds rate end of 2026", "outcomeType": "PSEUDO_NUMERIC", "probability": 0.41,
         "volume": 50, "isResolved": False, "url": "https://manifold.markets/u/ffr"},
    ],
    "kalshi": {"events": [
        {"event_ticker": "KXFEDDECISION-26DEC", "series_ticker": "KXFEDDECISION", "title": "Fed decision in Dec 2026?",
         "sub_title": "", "markets": [
             {"ticker": "KXFEDDECISION-26DEC-H25", "yes_sub_title": "Hike 25bps", "yes_bid_dollars": "0.76",
              "yes_ask_dollars": "0.78", "last_price_dollars": "0.77", "close_time": "2026-12-09T19:00:00Z"},
             {"ticker": "KXFEDDECISION-26DEC-H26", "yes_sub_title": "Hike >25bps", "yes_bid_dollars": "0.03",
              "yes_ask_dollars": "0.05", "last_price_dollars": "0.04", "close_time": "2026-12-09T19:00:00Z"},
             {"ticker": "KXFEDDECISION-26DEC-C25", "yes_sub_title": "Cut 25bps", "yes_bid_dollars": "0.00",
              "yes_ask_dollars": "0.60", "last_price_dollars": "0", "close_time": "2026-12-09T19:00:00Z"}]},
        {"event_ticker": "KXNBA-26", "series_ticker": "KXNBA", "title": "NBA champion", "markets": []},
    ], "cursor": ""},
}


def 假取(url, params):
    for k, u in xm.接口.items():
        if url == u:
            return 假回應[k]
    return None


題 = "Will the Federal Reserve raise the federal funds target range at its December 2026 FOMC meeting?"
單合約題 = "Will the Fed hike by exactly 25 bps at the December 2026 FOMC meeting?"


class 撈候選測試(unittest.TestCase):
    def setUp(self):
        xm._kalshi目錄 = None
        self.enterContext(patch.object(xm, "_取", 假取))

    def test_三家都撈得到而且價格來自接口(self):
        池 = xm.撈候選(題)
        self.assertEqual({c.平台 for c in 池}, {"polymarket", "manifold", "kalshi"})
        價 = {c.標題: c.價 for c in 池}
        self.assertAlmostEqual(價["Will the Fed increase rates by 25 bps after the December 2026 meeting?"], 0.84)
        self.assertAlmostEqual(價["Will the Fed hike in December 2026?"], 0.80)
        self.assertAlmostEqual(價["Fed decision in Dec 2026? — Hike 25bps"], 0.77)

    def test_沒人交易的五成_非是非題_已結束_價差太大都不收(self):
        標題 = {c.標題 for c in xm.撈候選(題)}
        self.assertNotIn("Will the Fed cut rates after the December 2026 meeting?", 標題)
        self.assertNotIn("Fed funds rate end of 2026", 標題)
        self.assertNotIn("Closed old market", 標題)
        self.assertNotIn("Fed decision in Dec 2026? — Cut 25bps", 標題)

    def test_接口壞掉就是空池(self):
        with patch.object(xm, "_取", lambda u, p: None):
            xm._kalshi目錄 = None
            self.assertEqual(xm.撈候選(題), [])

    def test_接口回傳怪格式不會當機(self):
        with patch.object(xm, "_取", lambda u, p: ["怪"] if "polymarket" in u else {"events": "怪"}):
            xm._kalshi目錄 = None
            self.assertEqual(xm.撈候選(題), [])


class v3修正測試(unittest.TestCase):
    def setUp(self):
        xm._kalshi目錄 = None
        self.enterContext(patch.object(xm, "_取", 假取))

    def test_題目寫聯準會_市場寫Fed也撈得到(self):
        標題 = {c.標題 for c in xm.撈候選(題)}
        self.assertIn("Fed decision in Dec 2026? — Hike 25bps", 標題)
        self.assertIn("Fed decision in Dec 2026? — Hike >25bps", 標題)

    def test_No排第一時讀的是Yes的價格(self):
        價 = {c.標題: c.價 for c in xm.撈候選(題)}
        self.assertAlmostEqual(價["Will the Fed pause in December 2026?"], 0.07)

    def test_不是是非題的Polymarket市場不收(self):
        self.assertNotIn("Who wins the Fed chair race?", {c.標題 for c in xm.撈候選(題)})

    def test_沒有雙邊報價不退回末筆成交價(self):
        self.assertIsNone(xm.kalshi價({"yes_bid_dollars": None, "yes_ask_dollars": None, "last_price_dollars": "0.30"}))
        self.assertIsNone(xm.kalshi價({"yes_bid_dollars": "0.10", "yes_ask_dollars": "0.60", "last_price_dollars": "0.30"}))

    def test_一家不能佔滿全部名額(self):
        多 = {"events": [{"slug": f"e{i}", "markets": [{"question": f"Fed hike December poly {i}",
               "outcomePrices": "[\"0.3\",\"0.7\"]", "volumeNum": 9}]} for i in range(60)]}
        def 取(url, params):
            return 多 if url == xm.接口["polymarket"] else 假取(url, params)
        with patch.object(xm, "_取", 取):
            xm._kalshi目錄 = None
            池 = xm.撈候選(題)
        self.assertLessEqual(len(池), xm.候選上限)
        self.assertTrue(any(c.平台 == "kalshi" for c in 池))
        self.assertTrue(any(c.平台 == "manifold" for c in 池))

    def test_同一事件也不接受模型自行相加(self):
        池 = [xm.候選("kalshi", "Hike 25", 0.32, "", "u"),
             xm.候選("kalshi", "Hold", 0.41, "", "u"),
             xm.候選("kalshi", "Hike >25", 0.17, "", "u")]
        for payload in ('{"same": [], "sum": [1, 2]}', '{"same": [], "sum": [1, 3]}'):
            with self.subTest(payload=payload):
                p, _ = asyncio.run(xm.挑選(單合約題, "r", "", 池, AsyncMock(return_value=payload)))
                self.assertIsNone(p)

    def test_整體升息題不以單一升幅覆蓋模型機率(self):
        池 = [xm.候選("kalshi", "Hike 25", 0.77, "", "u")]
        ask = AsyncMock(return_value='{"same":[1]}')
        p, reason = asyncio.run(xm.挑選(題, "r", "", 池, ask))
        self.assertIsNone(p)
        self.assertIn("只供研究", reason)
        ask.assert_not_awaited()

    def test_不同事件不准相加(self):
        池 = [xm.候選("kalshi", "A", 0.40, "", "u1"), xm.候選("polymarket", "B", 0.40, "", "u2")]
        p, _ = asyncio.run(xm.挑選(單合約題, "r", "", 池, AsyncMock(return_value='{"same": [], "sum": [1, 2]}')))
        self.assertIsNone(p)

    def test_只接受整數合約編號(self):
        self.assertEqual(xm.讀挑選('{"same":[1.5, 1, true, 2]}', 2), [1, 2])


class v4參考車做法測試(unittest.TestCase):
    def setUp(self):
        xm._kalshi目錄 = None

    def test_給Manifold和Polymarket的搜尋詞不含日期(self):
        for q in xm.搜尋詞(題, ("fed decision",)):
            self.assertNotRegex(q, r"december|2026|\d")

    def test_模型補的查詢詞_帶日期的整條丟掉(self):
        out = xm.讀查詢詞('{"synonyms": ["FOMC", "2026 hike", "Dec hike", "rate hike", 7], '
                         '"framings": ["Fed hikes in December", "fed decision"]}')
        self.assertEqual(out, ("fed decision", "FOMC", "rate hike"))

    def test_查詢詞模型壞掉就當沒有(self):
        self.assertEqual(asyncio.run(xm.想查詢詞(題, "r", AsyncMock(side_effect=RuntimeError))), ())
        self.assertEqual(xm.讀查詢詞("亂回"), ())

    def test_判定來源同網域的Kalshi事件排最前面(self):
        目錄 = {"events": [
            {"event_ticker": "KXWEIRD-1", "series_ticker": "KXWEIRD", "title": "Something unrelated",
             "settlement_sources": [{"name": "Fed", "url": "https://www.federalreserve.gov/monetarypolicy"}],
             "markets": [{"yes_sub_title": "Above 4.00%", "yes_bid_dollars": "0.40", "yes_ask_dollars": "0.42"}]},
            {"event_ticker": "KXKEYWORDS-1", "series_ticker": "KXKEYWORDS",
             "title": "Fed hike December 2026 federal funds target range",
             "settlement_sources": [{"url": "https://example.org/rules"}],
             "markets": [{"yes_sub_title": "Yes", "yes_bid_dollars": "0.50", "yes_ask_dollars": "0.52"}]}],
            "cursor": ""}
        with patch.object(xm, "_取", lambda u, p: 目錄 if u == xm.接口["kalshi"] else None):
            池 = xm.撈候選(題, (), "Resolves per https://federalreserve.gov/newsevents statement.")
        self.assertEqual(池[0].標題, "Something unrelated — Above 4.00%")

    def test_指定聯準會事件不在目錄時直接取得兩個合約(self):
        xm._kalshi目錄 = []
        原事件 = 假回應["kalshi"]["events"][0]
        事件 = {k: v for k, v in 原事件.items() if k != "markets"}
        回應 = {"event": 事件, "markets": 原事件["markets"]}
        地址 = xm.接口["kalshi"] + "/KXFEDDECISION-26DEC"
        with patch.object(xm, "_取", side_effect=lambda url, params: 回應 if url == 地址 else None):
            池 = xm.撈候選(題, (), "Source https://www.federalreserve.gov/monetarypolicy/")
        self.assertEqual({c.合約代號 for c in 池}, {"KXFEDDECISION-26DEC-H25", "KXFEDDECISION-26DEC-H26"})
        self.assertTrue(all(c.指定會議 for c in 池))

    def test_指定事件回答不同會議時不採用(self):
        with patch.object(xm, "_取", return_value={"event": {"event_ticker": "KXFEDDECISION-27JAN"},
                                                   "markets": 假回應["kalshi"]["events"][0]["markets"]}):
            self.assertIsNone(xm.kalshi指定事件("KXFEDDECISION-26DEC"))

    def test_網域比對(self):
        self.assertEqual(xm.網域("https://www.federalreserve.gov/a"), "federalreserve.gov")
        self.assertEqual(xm.網域("https://news.bbc.co.uk/x"), "bbc.co.uk")


class 挑選測試(unittest.TestCase):
    def setUp(self):
        xm._kalshi目錄 = None
        with patch.object(xm, "_取", 假取):
            self.池 = xm.撈候選(題)
        self.編號 = {c.標題: i for i, c in enumerate(self.池, 1)}

    def 挑(self, 回覆):
        return asyncio.run(xm.挑選(單合約題, "r", "2026-12-09", self.池, AsyncMock(return_value=回覆)))

    def test_提示裡看不到價格(self):
        提示 = xm.挑選提示(題, "r", "2026-12-09", self.池)
        for c in self.池:
            self.assertNotIn(f"{100*c.價:.0f}%", 提示)

    def test_選中三家一致取中位數(self):
        ids = [self.編號[t] for t in ("Will the Fed increase rates by 25 bps after the December 2026 meeting?",
                                      "Will the Fed hike in December 2026?", "Fed decision in Dec 2026? — Hike 25bps")]
        p, why = self.挑(json.dumps({"same": ids}))
        self.assertAlmostEqual(p, 0.80)
        self.assertIn("kalshi 77%", why)

    def test_模型回覆裡的數字絕不當價格(self):
        i = self.編號["Fed decision in Dec 2026? — Hike 25bps"]
        p, _ = self.挑(f'price is 99%! {{"same": [{i}], "price": 0.99}}')
        self.assertAlmostEqual(p, 0.77)

    def test_沒有同一件事(self):
        p, why = self.挑('{"same": []}')
        self.assertIsNone(p)
        self.assertIn("沒有一個是同一件事", why)

    def test_亂回或編號超出範圍(self):
        for 回覆 in ("我不知道", '{"same": [999, -1]}', '{"same": "3"}', "{壞掉的"):
            self.assertIsNone(self.挑(回覆)[0])

    def test_選中的市場互相矛盾就不照抄(self):
        池 = [xm.候選("kalshi", "A", 0.80, "", "u1"), xm.候選("manifold", "B", 0.40, "", "u2")]
        p, why = asyncio.run(xm.挑選(單合約題, "r", "", 池, AsyncMock(return_value='{"same": [1, 2]}')))
        self.assertIsNone(p)
        self.assertIn("不照抄", why)

    def test_極端價格被夾住(self):
        池 = [xm.候選("kalshi", "A", 0.999, "", "u")]
        p, _ = asyncio.run(xm.挑選(單合約題, "r", "", 池, AsyncMock(return_value='{"same": [1]}')))
        self.assertEqual(p, 0.98)

    def test_空池不呼叫模型(self):
        ask = AsyncMock()
        p, _ = asyncio.run(xm.挑選(題, "r", "", [], ask))
        self.assertIsNone(p)
        ask.assert_not_awaited()


class 法典測試(unittest.TestCase):
    def test_法典全過(self):
        xm.檢查法典()

    def test_關鍵字去掉停用字(self):
        self.assertEqual(xm.關鍵字("Will the Fed hike rates in December 2026?")[:4], ["fed", "hike", "december", "rates"])


# ══ 接上主程式的整合測試 ══
def 開(v="1"):
    return mock.patch.dict(os.environ, {"XIAOWANG_MARKET_FIRST": v})


class 主程式整合(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        from main import BinaryPrediction, BinaryQuestion, FallTemplateBot2026
        self.bot = FallTemplateBot2026(publish_reports_to_metaculus=False)
        self.q = BinaryQuestion(question_text=單合約題, resolution_criteria="r", fine_print="Fine print marker")
        self.llm = self.enterContext(patch.object(self.bot, "get_llm")).return_value
        self.llm.invoke = AsyncMock(return_value="reasons\nProbability: 22%")
        parser = self.enterContext(patch("main.structure_output"))
        parser.return_value = BinaryPrediction(prediction_in_decimal=0.22)
        xm._kalshi目錄 = None
        self.enterContext(patch.object(xm, "_取", 假取))

    async def test_開關關著完全不碰市場(self):
        with 開(""), patch.object(xm, "撈候選") as 撈:
            r = await self.bot._run_forecast_on_binary(self.q, "")
        撈.assert_not_called()
        self.assertAlmostEqual(r.prediction_value, 0.22)
        self.assertNotIn("市場優先", r.reasoning)

    async def test_開關開著照抄真實市場價(self):
        async def 回(prompt):
            if "Candidate markets" in prompt:
                self.assertIn("Fine print marker", prompt)
                i = [line for line in prompt.splitlines() if "Hike 25bps" in line][0].split(".")[0]
                return f'{{"same": [{i}]}}'
            return "reasons\nProbability: 22%"
        self.llm.invoke = AsyncMock(side_effect=回)
        with 開():
            r = await self.bot._run_forecast_on_binary(self.q, "")
        self.assertAlmostEqual(r.prediction_value, 0.77)
        self.assertIn("照抄同題市場價", r.reasoning)

    async def test_市場這一步出錯不影響交卷(self):
        with 開(), patch.object(xm, "撈候選", side_effect=RuntimeError("boom")):
            r = await self.bot._run_forecast_on_binary(self.q, "")
        self.assertAlmostEqual(r.prediction_value, 0.22)
        self.assertIn("市場檢查出錯", r.reasoning)


if __name__ == "__main__":
    unittest.main()
