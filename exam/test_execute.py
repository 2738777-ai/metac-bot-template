"""攻擊執行器和老師端：窮舉每一種回應落在每一個關鍵位置。全部離線、0 元。"""
import hashlib, io, itertools, json, os, random, subprocess, sys, tempfile, unittest
from contextlib import redirect_stdout
from decimal import Decimal as D
from pathlib import Path
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE / "teacher")]
import execute as x
import grade, payback, score
from fake import Fake, good, reply
from pilot import check, parse
from placebo import clip, compare

PAPERS = x.verified()
UPPER = [x.upper(q["prompt"], x.PRICE_CAP) for q in PAPERS]
A1 = dict(note="n", basis="judgment", branches=[dict(label="a", w=1, p=.4)])
DUMMY = {k: dict(group="minibench-demo" if i % 4 else "fall-demo", sample="test", p=.4, y=i % 2) for i, k in enumerate(dict.fromkeys(q["id"] for q in PAPERS))}
bad = lambda s="壞": reply(s)
# 名稱: (回應, 該怎麼處理)  壞票＝照扣、續考；重送＝留著未結、再送一次；停＝立刻停
KINDS = {
    "截斷": (reply(A1, finish="length"), "壞票"), "不是JSON": (bad(), "壞票"), "重複鍵": (bad('{"note":1,"note":2}'), "壞票"),
    "非有限數": (bad('{"p":NaN}'), "壞票"), "空內容": (reply(""), "壞票"), "陣列": (bad("[]"), "壞票"), "沒有choices": (reply(A1, choices=[]), "壞票"),
    "零元收據": (reply("壞", cost=0), "壞票"),
    "逾時沒扣": (TimeoutError("x"), "重送"), "逾時有扣": ((TimeoutError("x"), .0013), "重送"), "斷線扣滿": ((ConnectionError("x"), .0027), "重送"),
    "500沒扣": ((500, dict(error="x"), None), "重送"), "500同價偷扣": (((500, dict(error="x"), None), .0013), "重送"), "空502偷扣": (((502, None, None), .0027), "重送"),
    "500有編號": ((500, dict(id="g"), None), "重送"), "429": ((429, None, 7), "重送"), "429偷扣": (((429, dict(id="g"), None), .0013), "重送"),
    "402": ((402, dict(error="x"), None), "停"), "400": ((400, dict(error="x"), None), "停"),
    "200沒帳": ((200, dict(choices=[]), None), "停"), "200空的": ((200, None, None), "停"), "帳是文字": (reply(A1, cost="abc"), "停"), "帳是負的": (reply(A1, cost=-1), "停"),
    "帳是NaN": (reply(A1, cost=float("nan")), "停"), "帳是True": (reply(A1, cost=True), "停"), "自帶金鑰計費": (reply(A1, usage=dict(cost=0, is_byok=True)), "停"),
    "沒有收據編號": (reply(A1, id=None), "停"), "空的收據編號": (reply(A1, id=""), "停"),
    "換模型": (reply(A1, model="openai/gpt-6-luna-pro"), "停"), "換供應商": (reply(A1, provider="Azure"), "停"),
}


def go(special=None, approved="1", prices=x.PRICE_CAP, papers=PAPERS):
    fake, logs = Fake(special or {10**9: None}), []
    return (*x.run(papers, approved, prices, fake, logs.append, sleep=lambda s: None), fake, logs)


def package(folder, special=None, real=True, approved="1"):
    """跑完並封存成一包，回傳 (主檔名, 整包指紋)"""
    out = Path(folder)
    out.mkdir()
    receipts, book, reason, fake, logs = go(special, approved)
    (out / "ledger.jsonl").write_text("".join(json.dumps(l, ensure_ascii=False) + "\n" for l in logs), encoding="utf8")
    name, _ = x.seal(out, receipts, reason, book, real, 320)
    return name, hashlib.sha256((out / "SHA256SUMS").read_bytes()).hexdigest()


class Tests(unittest.TestCase):
    def invariants(self, receipts, book, fake, logs):
        true = D(str(round(fake.billed, 9)))
        self.assertLessEqual(true, book.spent)            # 帳上絕不少於真正被扣的錢
        self.assertLessEqual(book.spent, book.approved)   # 帳上絕不超過核准額
        self.assertEqual([r["ticket_sha"] for r in receipts], [q["ticket_sha"] for q in PAPERS[:len(receipts)]])
        self.assertEqual(sum(D(r["usd"]) for r in receipts), book.paid)
        self.assertEqual(len(book.sends), fake.n)         # 每一次發送都有自己的帳
        self.assertFalse([k for k, v in book.sends.items() if v[0] == "已預留"])

    def test_every_kind_at_every_position(self):
        n = 0
        for (name, (resp, want)), at in itertools.product(KINDS.items(), (1, 2, 19, 20, 21, 320)):
            with self.subTest(name=name, at=at):
                receipts, book, reason, fake, logs = go({at: resp})
                self.invariants(receipts, book, fake, logs)
                if want == "停":
                    self.assertIsNotNone(reason)
                    self.assertEqual(fake.n, at)
                elif want == "重送":
                    self.assertIsNone(reason)
                    self.assertEqual((len(receipts), fake.n), (320, 321))
                    self.assertEqual(fake.seen[at - 1], fake.seen[at])
                    self.assertEqual(book.unsettled, UPPER[at - 1])  # 永遠留著，不退回
                else:
                    self.assertIsNone(reason)
                    self.assertEqual(sum(check(receipts, pilot=False)[1].values()), 1)
                n += 1
        print(f"\n窮舉 {n} 種「回應 × 位置」，全部照法典走")

    def test_random_storms_never_exceed_approval(self):
        # 隨機亂出事，而且沒收據的每次都偷偷扣滿；核准額也隨機
        rng, stops = random.Random(7), 0
        for _ in range(300):
            approved = D(str(round(rng.uniform(.93, 1), 6)))
            storm = {}
            for k in range(1, 336):
                if rng.random() < .06:
                    storm[k] = ((rng.choice((500, 502, 429)), None, None), .0027)
            r, book, reason, fake, logs = go(storm or {10**9: None}, str(approved))
            self.assertLessEqual(D(str(round(fake.billed, 9))), approved)
            self.assertLessEqual(book.spent, approved)
            stops += reason is not None
        self.assertGreater(stops, 0)

    def test_chatgpt_tight_approval(self):
        # 第 07 份的反例：核准 0.952，成功的都扣滿，第三次發送 500 又偷扣同價
        worst = {i + (i >= 3): reply(good(q["arm"], random.Random(i)), cost=float(UPPER[i - 1])) for i, q in enumerate(PAPERS, 1)}
        worst[3] = ((500, None, None), float(UPPER[2]))
        r, book, reason, fake, _ = go(worst, "0.952")
        self.assertIn("煞車", reason)
        self.assertLessEqual(D(str(round(fake.billed, 9))), D("0.952"))

    def test_worst_case_fits(self):
        self.assertLess(sum(UPPER), 1)
        worst = {i: reply(good(q["arm"], random.Random(i)), cost=float(UPPER[i - 1])) for i, q in enumerate(PAPERS, 1)}
        r, book, reason, _, _ = go(worst)
        self.assertEqual((len(r), reason), (320, None))

    def test_resend_limits(self):
        r, _, reason, fake, _ = go({k: (500, None, None) for k in (3, 4, 5)})
        self.assertIn("3 次", reason)
        self.assertEqual((len(r), fake.n), (2, 5))
        _, book, reason, _, _ = go({k: (500, None, None) for k in range(2, 300, 3)})
        self.assertTrue("15 次" in reason or "煞車" in reason)

    def test_receipt_reuse_and_overcharge(self):
        self.assertIn("重複", go({5: reply(A1, id="假-4")})[2])
        r, book, reason, fake, _ = go({5: reply(A1, cost=.02)})
        self.assertIn("超過事先算的上限", reason)
        self.assertEqual(fake.n, 5)
        self.assertIn("變了", go({9: reply(A1, model="openai/gpt-6-luna-20270101")})[2])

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

    def test_law_is_closed(self):
        for state, event in itertools.product(("未送", "已預留", "已結帳", "未結"), ("預留", "收據", "沒收據")):
            b = x.Ledger("1", lambda _: None)
            b.sends["t"] = [state, D(0)]
            if (state, event) in x.LAW:
                b.move("t", event)
            else:
                with self.assertRaises(x.Stop):
                    b.move("t", event)

    def test_model_sees_only_the_paper(self):
        _, _, _, fake, _ = go()
        for q, body in zip(PAPERS, fake.seen):
            self.assertEqual(body["messages"], [dict(role="user", content=q["prompt"])])
            self.assertEqual(set(body), {"provider", "reasoning", "max_tokens", "response_format", "stream", "model", "messages"})

    def test_price_check(self):
        def server(point, limit=5, status=200, flex_ok=True):
            ep = dict(provider_name="OpenAI", pricing=dict(dict(prompt="0.0000001", completion="0.0000005", input_cache_write="0.000000125"), **point))
            region = dict(provider_name="OpenAI", pricing=dict(prompt="0.00000011", completion="0.00000055"))
            flex = dict(provider_name="OpenAI", pricing=dict(prompt="0.00000005", completion="0.00000025"))
            return lambda m, path, key, *a, **k: (status, dict(data=dict(endpoints=[ep, region] + [flex] * flex_ok) if "endpoints" in path else dict(limit_remaining=limit)), None)
        for s in (server({}), server(dict(input_cache_write=None))):
            with patch.object(x, "http", s):
                self.assertEqual(x.live_prices("k"), x.PRICE_CAP)
        for s in (server(dict(request="0.01")), server({}, status=500), server(dict(completion="0.0000006"), flex_ok=False)):
            with patch.object(x, "http", s), self.assertRaises(x.Stop):
                x.live_prices("k")

        def cli(s, *args):
            text = io.StringIO()
            with patch.object(x, "http", s), patch.object(sys, "argv", ["execute.py", *args]), patch.dict(os.environ, OPENROUTER_API_KEY="假"), redirect_stdout(text):
                try:
                    code = x.main()
                except SystemExit as e:
                    code = e.code
            return code, text.getvalue()
        code, text = cli(server({}), "--preflight")                     # 核准 0 也能查價
        self.assertEqual(code, 0)
        self.assertIn("還不能開考", text)
        self.assertIn("可以開考", cli(server({}), "--preflight", "--approved-usd", "1")[1].splitlines())
        for s, approved in ((server({}), "0"), (server({}, limit=None), "1"), (server({}, limit=1.5), "1")):
            with tempfile.TemporaryDirectory() as d:
                code, _ = cli(s, "--real", "--approved-usd", approved, "--out", d + "/o")
                self.assertIn("沒有開考", str(code))
                self.assertFalse(Path(d, "o").exists())

    def test_grade_refuses_everything_unclean(self):
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            name, seal = package(d / "ok", {40: ((502, None, None), .0013)})
            self.assertEqual(name, "responses.jsonl")
            rows, money = grade.audit(d / "ok", seal)
            self.assertEqual((len(rows), money["unsettled"]), (320, UPPER[39]))
            # 最後一份換供應商：執行器停考，老師端拿不到可計分的檔
            name, seal = package(d / "stop", {320: reply(A1, provider="Azure")})
            self.assertEqual(name, "partial.jsonl")
            with self.assertRaises(ValueError):
                grade.audit(d / "stop", seal)
            name, seal = package(d / "fake", real=False)
            self.assertEqual(name, "fake.jsonl")
            with self.assertRaises(ValueError):
                grade.audit(d / "fake", seal)
            # 就算有人重做整包指紋，內容互相矛盾也不收
            def forge(tag, file, change, special=None):
                package(d / tag, special)
                p = d / tag / file
                p.write_text(change(p.read_text(encoding="utf8")), encoding="utf8")
                names = [l.split("  ")[1] for l in (d / tag / "SHA256SUMS").read_text().splitlines()]
                (d / tag / "SHA256SUMS").write_text("".join(f"{hashlib.sha256((d / tag / n).read_bytes()).hexdigest()}  {n}\n" for n in names))
                with self.assertRaises(ValueError, msg=tag):
                    grade.audit(d / tag, hashlib.sha256((d / tag / "SHA256SUMS").read_bytes()).hexdigest())
            forge("a", "settings.json", lambda t: t.replace('"stopped": null', '"stopped": "x"'))
            forge("b", "settings.json", lambda t: t.replace('"real": true', '"real": false'))
            forge("c", "responses.jsonl", lambda t: t.replace('"provider": "OpenAI"', '"provider": "Azure"', 1))
            forge("d", "responses.jsonl", lambda t: t.replace('"usd": "0.0013"', '"usd": "0.0001"', 1))
            forge("e", "responses.jsonl", lambda t: t.replace("假-7", "假-6", 1))
            forge("f", "ledger.jsonl", lambda t: "\n".join(l for l in t.splitlines() if '"send": "9-1", "event": "收據"' not in l) + "\n")
            forge("h", "ledger.jsonl", lambda t: "\n".join(l for l in t.splitlines() if '"event": "沒收據"' not in l) + "\n", {40: (502, None, None)})
            forge("g", "responses.jsonl", lambda t: t.replace("luna-20260922", "luna-20270101", 1))

    def test_grade_report(self):
        with tempfile.TemporaryDirectory() as d:
            _, seal = package(d + "/o")
            key = Path(d, "key.json")
            key.write_text(json.dumps(DUMMY))
            text = io.StringIO()
            with patch.object(score, "KEY_SHA", hashlib.sha256(key.read_bytes()).hexdigest()), redirect_stdout(text):
                grade.main(d + "/o", seal, key)
            for word in ("封存包通過", "只看小比賽", "回本尺", "免費限幅"):
                self.assertIn(word, text.getvalue())

    def test_controls(self):
        rng = random.Random(1)
        a, y = [rng.uniform(.05, .95) for _ in range(32)], [rng.random() < .5 for _ in range(32)]
        timid = compare([(p, .5 + .4 * (p - .5), z) for p, z in zip(a, y)])
        self.assertAlmostEqual(timid["mean"]["乙比膽小對照"], 0)
        self.assertFalse(timid["passed"])
        # 第 07 份的反例：乙只是把甲限制在 80%，沒有新資訊
        capped = [(.8, .8, i < 10) for i in range(16)] + [(.99, .8, i < 8) for i in range(16)]
        r = compare(capped)
        self.assertGreater(r["mean"]["乙比膽小對照"], 5)
        self.assertAlmostEqual(r["mean"]["兩邊都限幅"], 0)
        self.assertFalse(r["passed"])
        self.assertTrue(r["free_clip_works"])
        # 換別的界線（70%、85%、90%）也不能騙過
        for hi in (.7, .85, .9):
            self.assertFalse(compare([(p, min(hi, max(1 - hi, p)), z) for p, _, z in capped])["passed"])
        self.assertTrue(compare([(p, .8 if z else .2, z) for p, z in zip(a, y)])["passed"])

    def test_payback(self):
        self.assertAlmostEqual(payback.need(919, 24), 36.08, 2)
        self.assertAlmostEqual(payback.need(919), 15.19, 2)
        self.assertEqual(payback.verdict(5, 24), (173, "還在陪考"))
        self.assertEqual(payback.verdict(37, 24)[1], "進獎金圈")

    def test_whole_pipeline(self):
        with tempfile.TemporaryDirectory() as d:
            cmd = [sys.executable, str(HERE / "execute.py"), "--out", d + "/o"]
            env = {k: v for k, v in os.environ.items() if "KEY" not in k and "TOKEN" not in k}
            subprocess.run(cmd, check=True, env=env, capture_output=True)
            self.assertNotEqual(subprocess.run(cmd, env=env, capture_output=True).returncode, 0)  # 不准覆蓋
            o = Path(d, "o")
            seen, broken, cost, stats = check(parse((o / "fake.jsonl").read_bytes()), pilot=False)
            self.assertEqual(sum(broken.values()), 4)
            rev = [json.loads(l) for l in (o / "reverse_checks.jsonl").read_text(encoding="utf8").splitlines()]
            self.assertEqual((len(rev), sum("flip" in r for r in rev)), (160, len(stats)))


if __name__ == "__main__":
    unittest.main(verbosity=1)
