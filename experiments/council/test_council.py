"""離線測試：不連網、不花錢。用假的題庫、假的模型清單、假的模型回答跑完 plan → run → score。"""
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).parent))
import council as c  # noqa: E402

DAY = 86400
JAN1 = 1767225600  # 2026-01-01


def 假清單(上架日差=0):
    return {"data": [dict(id=mid, created=JAN1 + (100 + 上架日差) * DAY,
                          pricing=dict(prompt="0.000001", completion="0.000002")) for mid in c.模型.values()]}


題目 = {"questions": [
    dict(id="a1", source="kalshi", question="Will A happen?", resolution_criteria="r", background="",
         market_info_close_datetime="2026-11-01T00:00:00Z", freeze_datetime_value="0.7"),
    dict(id="b2", source="metaculus", question="Will B happen?", resolution_criteria="r", background="bg",
         market_info_close_datetime="2026-11-01T00:00:00Z", freeze_datetime_value="0.2"),
    dict(id="c3", source="acled", question="data q", resolution_criteria="r"),
    dict(id="d4", source="manifold", question="Not resolved yet", resolution_criteria="r"),
]}
答案 = {"resolutions": [
    dict(id="a1", source="kalshi", resolution_date="2026-10-20", resolved_to=1.0, resolved=True),
    dict(id="b2", source="metaculus", resolution_date="2026-10-30", resolved_to=0.0, resolved=True),
    dict(id="c3", source="acled", resolution_date="2026-10-20", resolved_to=1.0, resolved=True),
    dict(id="d4", source="manifold", resolution_date="2026-10-20", resolved_to=0.6, resolved=False),
]}


class 假回應(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def 假下載(上架日差=0, 記錄=None, 剩=None):
    def f(url, headers=None, timeout=60):
        if 記錄 is not None:
            記錄.append(url)
        if url.endswith("/key"):
            return json.dumps({"data": {"limit": 1.0, "usage": 0.9, "limit_remaining": 剩}}).encode()
        if "models" in url:
            return json.dumps(假清單(上架日差)).encode()
        if "question_sets" in url:
            return json.dumps(題目).encode()
        return json.dumps(答案).encode()
    return f


def 假模型(req, timeout=120):
    body = json.loads(req.data)
    p = {"openai/gpt-4o-2024-11-20": 60}.get(body["model"], 30)
    text = f"thinking...\nProbability: {p}%"
    return 假回應(json.dumps(dict(model=body["model"], choices=[dict(message=dict(content=text))],
                                 usage=dict(cost=0.001, completion_tokens=20))).encode())


class 測試(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp()) / "out"

    def test_法典(self):
        c.檢查法典()

    def test_讀機率(self):
        self.assertAlmostEqual(c.讀機率("x\nProbability: 42%"), 0.42)
        self.assertAlmostEqual(c.讀機率("Probability: 0%"), 0.01)
        self.assertIsNone(c.讀機率("no answer"))
        self.assertAlmostEqual(c.讀機率("Probability: 10%\nProbability: 80%"), 0.80)

    def test_模型太新就零花費結束(self):
        with mock.patch.object(c, "下載", 假下載(上架日差=400)):
            with self.assertRaises(SystemExit):
                c.main(["plan", "--out", str(self.tmp), "--sets", "2026-10-11"])

    def test_選題不含沒揭曉和非市場題(self):
        with mock.patch.object(c, "下載", 假下載()):
            c.main(["plan", "--out", str(self.tmp), "--sets", "2026-10-11"])
        計畫 = json.loads((self.tmp / "plan.json").read_text())
        self.assertEqual(sorted(q["id"] for q in 計畫["題"]), ["a1", "b2"])
        self.assertNotIn("resolved_to", json.dumps(計畫))

    def test_沒有金鑰就零花費(self):
        with mock.patch.object(c, "下載", 假下載()):
            c.main(["plan", "--out", str(self.tmp), "--sets", "2026-10-11"])
        with mock.patch.dict("os.environ", {"OPENROUTER_API_KEY": ""}), \
                mock.patch.object(c.urllib.request, "urlopen") as u:
            with self.assertRaises(SystemExit):
                c.main(["run", "--out", str(self.tmp)])
            u.assert_not_called()

    def test_全流程與封存先於讀答案(self):
        紀錄 = []
        with mock.patch.object(c, "下載", 假下載(記錄=紀錄)):
            c.main(["plan", "--out", str(self.tmp), "--sets", "2026-10-11"])
        with mock.patch.dict("os.environ", {"OPENROUTER_API_KEY": "k"}), \
                mock.patch.object(c, "下載", 假下載()), \
                mock.patch.object(c.urllib.request, "urlopen", 假模型):
            c.main(["run", "--out", str(self.tmp), "--max-usd", "1"])
        預測 = json.loads((self.tmp / "predictions.json").read_text())
        self.assertEqual(預測["完成"], 2)
        self.assertEqual(len(預測["列"][0]["結果"]), 8)   # 3 次 GPT-4o + 3 次強模型 + 谷歌 + 深度求索（謀士團共用強模型第 1 次）
        self.assertAlmostEqual(預測["已花美元"], 0.016)
        with mock.patch.object(c, "下載", 假下載()):
            c.main(["score", "--out", str(self.tmp)])
        報告 = (self.tmp / "report.md").read_text()
        self.assertIn("謀士團", 報告)
        逐題 = {r["key"].split(":")[-1]: r for r in json.loads((self.tmp / "scored.json").read_text())}
        self.assertAlmostEqual(逐題["a1"]["對照：GPT-4o 問三次（中位數）"], 0.60)
        self.assertAlmostEqual(逐題["a1"]["謀士團：三家各問一次（中位數）"], 0.30)

    def test_改過預測就拒絕計分(self):
        with mock.patch.object(c, "下載", 假下載()):
            c.main(["plan", "--out", str(self.tmp), "--sets", "2026-10-11"])
        with mock.patch.dict("os.environ", {"OPENROUTER_API_KEY": "k"}), \
                mock.patch.object(c, "下載", 假下載()), \
                mock.patch.object(c.urllib.request, "urlopen", 假模型):
            c.main(["run", "--out", str(self.tmp)])
        p = self.tmp / "predictions.json"
        p.write_text(p.read_text().replace("0.3", "0.9"))
        with self.assertRaises(SystemExit):
            c.main(["score", "--out", str(self.tmp)])

    def test_預算用完就停(self):
        with mock.patch.object(c, "下載", 假下載()):
            c.main(["plan", "--out", str(self.tmp), "--sets", "2026-10-11"])
        with mock.patch.dict("os.environ", {"OPENROUTER_API_KEY": "k"}), \
                mock.patch.object(c, "下載", 假下載()), \
                mock.patch.object(c.urllib.request, "urlopen", 假模型):
            c.main(["run", "--out", str(self.tmp), "--max-usd", "0.005"])
        預測 = json.loads((self.tmp / "predictions.json").read_text())
        self.assertEqual(預測["停"], "預算")
        self.assertLessEqual(預測["已花美元"], 0.005 + 1e-9)


class 額度查詢失敗測試(unittest.TestCase):
    def test_查不到額度就零花費(self):
        tmp = Path(tempfile.mkdtemp()) / "out"
        with mock.patch.object(c, "下載", 假下載()):
            c.main(["plan", "--out", str(tmp), "--sets", "2026-10-11"])

        def 壞(url, headers=None, timeout=60):
            raise c.urllib.error.URLError("down")
        with mock.patch.dict("os.environ", {"OPENROUTER_API_KEY": "k"}), \
                mock.patch.object(c, "下載", 壞), \
                mock.patch.object(c.urllib.request, "urlopen") as u:
            with self.assertRaises(SystemExit):
                c.main(["run", "--out", str(tmp)])
            u.assert_not_called()


class 拒絕測試(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp()) / "out"
        with mock.patch.object(c, "下載", 假下載()):
            c.main(["plan", "--out", str(self.tmp), "--sets", "2026-10-11"])

    def test_連續被拒絕就停並記下原因(self):
        次數 = []

        def 拒絕(req, timeout=120):
            次數.append(1)
            raise c.urllib.error.HTTPError(req.full_url, 403, "Forbidden", {},
                                           io.BytesIO(b'{"error":{"message":"Key limit exceeded"}}'))
        with mock.patch.dict("os.environ", {"OPENROUTER_API_KEY": "k"}), \
                mock.patch.object(c, "下載", 假下載()), \
                mock.patch.object(c.urllib.request, "urlopen", 拒絕):
            c.main(["run", "--out", str(self.tmp)])
        預測 = json.loads((self.tmp / "predictions.json").read_text())
        self.assertIn("Key limit exceeded", 預測["停"])
        self.assertLessEqual(len(次數), c.連續拒絕上限 + 6)   # 最多多打一輪並行中的請求

    def test_金鑰剩不多就自動調低上限(self):
        with mock.patch.dict("os.environ", {"OPENROUTER_API_KEY": "k"}), \
                mock.patch.object(c, "下載", 假下載(剩=0.06)), \
                mock.patch.object(c.urllib.request, "urlopen", 假模型):
            c.main(["run", "--out", str(self.tmp), "--max-usd", "3"])
        預測 = json.loads((self.tmp / "predictions.json").read_text())
        self.assertLessEqual(預測["已花美元"], 0.0100001)
        self.assertEqual(預測["停"], "預算")

    def test_缺票的題不進主表(self):
        def 半壞(req, timeout=120):
            body = json.loads(req.data)
            if body["model"].startswith("deepseek") and "A happen" in body["messages"][0]["content"]:
                return 假回應(json.dumps(dict(model=body["model"], choices=[dict(message=dict(content="..."),
                              finish_reason="length")], usage=dict(cost=0.001))).encode())
            return 假模型(req, timeout)
        with mock.patch.dict("os.environ", {"OPENROUTER_API_KEY": "k"}), \
                mock.patch.object(c, "下載", 假下載()), \
                mock.patch.object(c.urllib.request, "urlopen", 半壞):
            c.main(["run", "--out", str(self.tmp)])
        with mock.patch.object(c, "下載", 假下載()):
            c.main(["score", "--out", str(self.tmp)])
        逐題 = json.loads((self.tmp / "scored.json").read_text())
        self.assertEqual([r["key"].split(":")[-1] for r in 逐題], ["b2"])
        self.assertIn("可計分 1 題", (self.tmp / "report.md").read_text())


if __name__ == "__main__":
    unittest.main()
