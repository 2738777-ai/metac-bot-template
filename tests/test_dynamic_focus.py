"""動態焦距：照法典逐條測。不連網、不叫模型。"""
import asyncio, os, sys, unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

規矩 = "[共同]\n共同段\n[中焦]\n中焦段\n[遠焦]\n遠焦段"
RESEARCH = "研究段"


def 提示(research: str, 背景: str = "") -> str:
    return (f"Question: Q?\nBackground: {背景}\nYour research assistant says:\n{research}\n\nToday is 2026-12-03.\n"
            "The last thing you write is your final answer as: \"Probability: ZZ%\", 0-100")


class 動態焦距(unittest.TestCase):
    def setUp(self):
        self.env = patch.dict(os.environ, {"XIAOWANG_LENS": "1", "XIAOWANG_RESEARCH_RULES": RESEARCH, "XIAOWANG_FORECAST_RULES": 規矩})
        self.env.start()
        import xiaowang_lens; self.xw = xiaowang_lens

    def tearDown(self):
        self.env.stop()

    def test_法典一_沒有來源用遠焦(self):
        out = self.xw.add_forecast(提示("沒有網址的研究"))
        self.assertIn("遠焦段", out); self.assertNotIn("中焦段", out); self.assertIn("共同段", out)

    def test_法典一_三條不同來源用中焦(self):
        r = "見 https://a.com/1 、https://b.org/x 和 https://c.net/y。"
        out = self.xw.add_forecast(提示(r))
        self.assertIn("中焦段", out); self.assertNotIn("遠焦段", out)

    def test_法典一_同一網址重複只算一條(self):
        r = "https://a.com/1 https://a.com/1. https://a.com/1"
        self.assertEqual(self.xw.research_sources(提示(r)), 1)
        self.assertIn("遠焦段", self.xw.add_forecast(提示(r)))

    def test_法典三_研究段外的網址不算(self):
        p = 提示("沒有網址", 背景="https://x.com https://y.com https://z.com")
        self.assertEqual(self.xw.research_sources(p), 0)

    def test_法典二_沒有標記就整段照舊(self):
        with patch.dict(os.environ, {"XIAOWANG_FORECAST_RULES": "舊版整段規矩"}):
            out = self.xw.add_forecast(提示("https://a.com https://b.com https://c.com"))
        self.assertIn("舊版整段規矩", out)

    def test_法典二_少一段標記也照整段(self):
        with patch.dict(os.environ, {"XIAOWANG_FORECAST_RULES": "[共同]\nx\n[中焦]\ny"}):
            out = self.xw.add_forecast(提示(""))
        self.assertIn("[共同]", out)

    def test_法典四_只印焦距不印規矩(self):
        from io import StringIO
        with patch("sys.stdout", new=StringIO()) as o:
            self.xw.add_forecast(提示(""))
        self.assertIn("焦距：遠焦", o.getvalue()); self.assertNotIn("遠焦段", o.getvalue())

    def test_答案句仍在最後(self):
        out = self.xw.add_forecast(提示(""))
        self.assertTrue(out.rstrip().splitlines()[-1].startswith("The last thing you write"))

    def test_法典六_開關關閉一字不差(self):
        p = 提示("https://a.com https://b.com https://c.com")
        with patch.dict(os.environ, {"XIAOWANG_LENS": "0"}):
            self.assertEqual(self.xw.add_forecast(p), p)

    def test_接上正式機器人的是非題提示(self):
        import main
        from main import BinaryQuestion, FallTemplateBot2026
        bot = FallTemplateBot2026(publish_reports_to_metaculus=False); 抓 = {}
        async def 假(prompt, *a, **k):
            抓["p"] = prompt; raise RuntimeError("stop")
        with patch.object(bot, "get_llm") as g:
            g.return_value.invoke = 假
            with self.assertRaises(RuntimeError):
                asyncio.run(bot._run_forecast_on_binary(BinaryQuestion(question_text="Q?"), "見 https://a.com https://b.com https://c.com"))
        self.assertIn("中焦段", 抓["p"]); self.assertNotIn("遠焦段", 抓["p"])


if __name__ == "__main__":
    unittest.main()
