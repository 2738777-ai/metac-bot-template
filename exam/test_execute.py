"""攻擊執行器：窮舉每一種回應落在每一個關鍵位置。全部離線、0 元。"""
import hashlib, itertools, json, os, subprocess, sys, tempfile, unittest
from decimal import Decimal as D
from pathlib import Path
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE / "teacher")]
import execute as x
import score
from fake import Fake, good, reply
from pilot import check, parse

PAPERS = x.verified()
A1 = dict(note="n", basis="judgment", branches=[dict(label="a", w=1, p=.4)])
ids = list(dict.fromkeys(q["id"] for q in PAPERS))
DUMMY = {k: dict(group="demo", sample="test", p=.4, y=i % 2) for i, k in enumerate(ids)}
bad = lambda s="壞": reply(s)
# 名稱: (回應, 該怎麼處理)  壞票＝照扣、續考；停＝立刻停
KINDS = {
    "截斷": (reply(A1, finish="length"), "壞票"), "不是JSON": (bad(), "壞票"), "重複鍵": (bad('{"note":1,"note":2}'), "壞票"),
    "非有限數": (bad('{"p":NaN}'), "壞票"), "空內容": (reply(""), "壞票"), "陣列": (bad("[]"), "壞票"), "沒有choices": (reply(A1, choices=[]), "壞票"),
    "零元收據": (reply("壞", cost=0), "壞票"),
    "逾時沒扣": (TimeoutError("x"), "重送"), "斷線沒扣": (ConnectionError("x"), "重送"), "500沒扣": ((500, dict(error="x")), "重送"), "空502沒扣": ((502, None), "重送"),
    "逾時有扣": ((TimeoutError("x"), None, .001), "停"), "500有扣": ((500, dict(error="x"), .001), "停"), "500有編號": ((500, dict(id="g")), "停"), "402": ((402, dict(error="x")), "停"),
    "200沒帳": ((200, dict(choices=[])), "停"), "帳是文字": (reply(A1, cost="abc"), "停"), "帳是負的": (reply(A1, cost=-1), "停"), "帳是NaN": (reply(A1, cost=float("nan")), "停"), "帳是True": (reply(A1, cost=True), "停"),
    "自帶金鑰計費": (reply(A1, usage=dict(cost=0, is_byok=True)), "停"), "超收": (reply(A1, cost=.02), "停"),
    "換模型": (reply(A1, model="openai/gpt-6-luna-pro"), "停"), "換版本": (reply(A1, model="openai/gpt-6-luna-20270101"), "停"), "換供應商": (reply(A1, provider="Azure"), "停"),
    "429有編號": ((429, dict(id="g", usage=dict(cost=.001))), "停"),
}


def go(special=None, approved="1", prices=x.PRICE_CAP, papers=PAPERS, others=None, meter=None):
    fake, logs = Fake(special or {10**9: None}), []
    fake.others = others or {}
    out = x.run(papers, approved, prices, fake, logs.append, meter or fake.meter, sleep=lambda s: None)
    return (*out, fake, logs)


class Tests(unittest.TestCase):
    def invariants(self, receipts, book, fake, logs, approved=D(1)):
        self.assertLessEqual(book.spent + book.reserved, approved)
        self.assertEqual(book.reserved, 0)
        self.assertEqual([r["ticket_sha"] for r in receipts], [q["ticket_sha"] for q in PAPERS[:len(receipts)]])
        settled = [l["ticket_sha"] for l in logs if l["event"] == "收據"]
        self.assertEqual(len(settled), len(set(settled)))
        self.assertGreaterEqual(book.spent + D("0.000001"), D(str(round(fake.billed, 9))))  # 帳上絕不少於真正被扣的錢
        self.assertLessEqual(sum(D(r["usd"]) for r in receipts), book.spent)

    def test_every_kind_at_every_position(self):
        n = 0
        for (name, (resp, want)), at in itertools.product(KINDS.items(), (1, 2, 19, 20, 21, 320)):
            if name == "換版本" and at == 1:
                continue  # 第一份就是新版本不算「換」，另外測
            with self.subTest(name=name, at=at):
                receipts, book, reason, fake, logs = go({at: resp})
                self.invariants(receipts, book, fake, logs)
                if want == "停":
                    self.assertIsNotNone(reason)
                    self.assertEqual(fake.n, at)  # 停下後一份都不再送
                elif want == "重送":
                    self.assertIsNone(reason)
                    self.assertEqual((len(receipts), fake.n), (320, 321))
                    self.assertEqual(fake.seen[at - 1], fake.seen[at])
                else:
                    self.assertIsNone(reason)
                    self.assertEqual(len(receipts), 320)
                    self.assertEqual(sum(check(receipts, pilot=False)[1].values()), 1)
                n += 1
        print(f"\n窮舉 {n} 種「回應 × 位置」，全部照法典走")

    def test_unknown_bill_counts_as_spent(self):
        _, book, reason, _, _ = go({5: (TimeoutError(), None, .001)})
        self.assertIn("帳不明", reason)
        self.assertEqual(book.spent, D("0.0013") * 4 + x.upper(PAPERS[4]["prompt"], x.PRICE_CAP))

    def test_rate_limit(self):
        r, book, reason, fake, logs = go({3: (429, dict(error="slow")), 4: (429, None)})
        self.assertIsNone(reason)
        self.assertEqual((len(r), fake.n), (320, 322))
        self.invariants(r, book, fake, logs)
        self.assertEqual(fake.seen[2], fake.seen[4])  # 重送的是同一份
        r, book, reason, fake, _ = go({k: (429, None) for k in (3, 4, 5)})
        self.assertIn("3 次", reason)
        self.assertEqual((len(r), fake.n), (2, 5))

    def test_resend_needs_proof(self):
        # 查用量那一刻，正式小王剛好也在花錢：分不清是誰扣的，寧可停
        self.assertIn("帳不明", go({9: (500, None)}, others={9: .08})[2] or "")
        r, _, reason, fake, _ = go({k: (500, None) for k in (3, 4, 5)})
        self.assertEqual((len(r), fake.n), (2, 5))
        self.assertIn("3 次", reason)
        r, _, reason, fake, _ = go({k: (500, None) for k in range(2, 300, 3)})
        self.assertIn("15 次", reason)
        def blind():
            raise ConnectionError
        r, book, reason, fake, _ = go(meter=blind)
        self.assertEqual((fake.n, book.spent), (0, 0))
        self.assertIsNotNone(reason)

    def test_pilot_stop(self):
        self.assertIsNone(go({1: bad(), 21: bad(), 22: bad()})[2])
        r, _, reason, fake, _ = go({1: bad(), 2: bad()})
        self.assertIn("前 20 份", reason)
        self.assertEqual((len(r), fake.n), (20, 20))

    def test_money_gate_sends_nothing(self):
        for approved, prices in (("0", x.PRICE_CAP), ("0.5", x.PRICE_CAP), ("3", x.PRICE_CAP), ("-1", x.PRICE_CAP), ("1", (D(".2"), D(".5"))), ("1", (D(".1"), D(".6"))), ("1", (D(0), D(".5")))):
            r, book, reason, fake, _ = go(approved=approved, prices=prices)
            self.assertIsNotNone(reason)
            self.assertEqual((fake.n, book.spent, r), (0, 0, []))

    def test_worst_case_fits(self):
        total = sum(x.upper(q["prompt"], x.PRICE_CAP) for q in PAPERS)
        self.assertLess(total, 1)
        worst = {i: reply(good(q["arm"], __import__("random").Random(i)), cost=float(x.upper(q["prompt"], x.PRICE_CAP))) for i, q in enumerate(PAPERS, 1)}
        r, book, reason, _, _ = go(worst)
        self.assertEqual((len(r), reason), (320, None))
        self.assertLessEqual(book.spent, 1)

    def test_law_is_closed(self):
        for state, event in itertools.product(("未送", "已預留", "已結帳", "帳不明"), ("預留", "收據", "未受理", "查無扣款", "不明")):
            b = x.Ledger("1", lambda _: None)
            b.state["t"] = state
            if (state, event) in x.LAW:
                b.move("t", event)
            else:
                with self.assertRaises(x.Stop):
                    b.move("t", event)

    def test_model_sees_only_the_paper(self):
        _, _, _, fake, _ = go()
        for q, body in zip(PAPERS, fake.seen):
            self.assertEqual(body["messages"], [dict(role="user", content=q["prompt"])])
            text = json.dumps(body, ensure_ascii=False)
            for leak in (q["sha"], q["ticket_sha"], f'"{q["id"]}"', "tools", "plugins", "web"):
                self.assertNotIn(leak, text.replace(json.dumps(q["prompt"], ensure_ascii=False), ""))
            self.assertNotIn("temperature", body)

    def test_preflight(self):
        def server(point, limit=5, status=200, flex_ok=True):
            ep = dict(provider_name="OpenAI", name="OpenAI | luna", tag="openai", pricing=dict(dict(prompt="0.0000001", completion="0.0000005", input_cache_write="0.000000125"), **point))
            region = dict(provider_name="OpenAI", name="US", pricing=dict(prompt="0.00000011", completion="0.00000055"))
            flex = dict(provider_name="OpenAI", name="flex", tag="openai/flex", pricing=dict(prompt="0.00000005", completion="0.00000025"))
            return lambda m, path, key, *a, **k: (status, dict(data=dict(endpoints=[ep, region] + [flex] * flex_ok) if "endpoints" in path else dict(limit_remaining=limit)))
        with patch.object(x, "http", server({})):
            self.assertEqual(x.live_prices("k"), x.PRICE_CAP)
            x.enough_left("k", D(1))
        for s in (server(dict(request="0.01")), server({}, status=500), server(dict(completion="0.0000006"), flex_ok=False)):
            with patch.object(x, "http", s), self.assertRaises(x.Stop):
                x.live_prices("k")
        with patch.object(x, "http", server({}, limit=1.5)), self.assertRaises(x.Stop):
            x.enough_left("k", D(".9"))

    def test_placebo(self):
        import random
        from placebo import compare
        rng = random.Random(1)
        a = [rng.uniform(.05, .95) for _ in range(32)]
        y = [rng.random() < .5 for _ in a]
        timid = compare([(p, .5 + .4 * (p - .5), z) for p, z in zip(a, y)])  # 只縮不加判斷：對照後應該剛好歸零
        self.assertAlmostEqual(timid["fair"], 0)
        self.assertFalse(timid["passed"])
        skilled = compare([(p, .8 if z else .2, z) for p, z in zip(a, y)])
        self.assertTrue(skilled["passed"])

    def test_whole_pipeline(self):
        with tempfile.TemporaryDirectory() as d:
            cmd = [sys.executable, str(HERE / "execute.py"), "--out", d + "/o"]
            env = {k: v for k, v in os.environ.items() if "KEY" not in k and "TOKEN" not in k}
            subprocess.run(cmd, check=True, env=env, capture_output=True)
            self.assertNotEqual(subprocess.run(cmd, env=env, capture_output=True).returncode, 0)  # 不准覆蓋
            o = Path(d, "o")
            for line in (o / "SHA256SUMS").read_text().splitlines():
                h, name = line.split("  ")
                self.assertEqual(h, hashlib.sha256((o / name).read_bytes()).hexdigest())
            seen, broken, cost, stats = check(parse((o / "responses.jsonl").read_bytes()), pilot=False)
            self.assertEqual(sum(broken.values()), 4)
            out, lost = score.aggregate(seen, DUMMY)
            self.assertEqual((len(out), lost), (32, []))
            rev = [json.loads(l) for l in (o / "reverse_checks.jsonl").read_text(encoding="utf8").splitlines()]
            self.assertEqual((len(rev), sum("flip" in r for r in rev)), (160, len(stats)))


if __name__ == "__main__":
    unittest.main(verbosity=1)
