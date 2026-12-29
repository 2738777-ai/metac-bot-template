"""小王同模型對照考：付費執行器。預設假回應，不連網、不扣款。

生命週期法典。單位是「每一次發送」，不是每一份考卷；引擎只能照這張表走。
  未送 --預留--> 已預留      先記下最高費用，才准送出
  已預留 --收據--> 已結帳    好票、壞票都照實扣；壞票不補、不重抽
  已預留 --沒收據--> 未結    斷線、限流、伺服器出錯：一律當成已扣最高價，永遠不退回
紅線
  1. 每次送出前：已付＋所有未結＋剩下全部考卷的最高價，不得超過核准額。
     所以就算每一次沒收據的發送都真的被扣款，也不會超過核准額。
  2. 不用金鑰累計用量推論「這次沒扣錢」。
  3. 沒收據時可以重送同一份（還沒看到任何答案，不算重抽）；同一份最多送 3 次，整場最多重送 15 次。
  4. 帳看不懂、收據編號缺少或重複、模型或供應商變了：停。
  5. 停考的批次不會產生 responses.jsonl，計分器無從計分。
"""
import argparse, hashlib, json, os, re, sys, time
from decimal import Decimal as D
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE / "runner"))
from budget import allow  # 只用來算每份的最高價
from candidate import stress, validate, verified
from pilot import MODEL, check, pairs

LAW = {("未送", "預留"): "已預留", ("已預留", "收據"): "已結帳", ("已預留", "沒收據"): "未結"}
OUTPUT_CAP = 5000            # 含推理
PRICE_CAP = (D("0.125"), D("0.50"))  # 每百萬字元單位；輸入取「一般」和「快取寫入」較貴的那個
KEEP_FOR_XIAOWANG = D(1)     # 同一把金鑰至少留 1 美元額度給正式小王
SETTINGS = dict(
    provider={"only": ["openai"], "allow_fallbacks": False, "require_parameters": True, "max_price": {"prompt": 0.1, "completion": 0.5}},
    reasoning={"effort": "medium"}, max_tokens=OUTPUT_CAP, response_format={"type": "json_object"}, stream=False)
SETTINGS_ID = "luna-" + hashlib.sha256(json.dumps(SETTINGS, sort_keys=True).encode()).hexdigest()[:16]
MODEL_OK = re.compile(re.escape(MODEL) + r"(-\d{8})?")


class Stop(Exception):
    """停考。已經拿到的收據都保留。"""


def request_body(prompt):
    """模型只看得到這一份考題：不送題號、組別、指紋或其他票。"""
    return dict(SETTINGS, model=MODEL, messages=[{"role": "user", "content": prompt}])


def money(x):
    if type(x) not in (int, float, str):
        raise ValueError("沒有金額")
    try:
        v = D(str(x))
    except ArithmeticError as e:
        raise ValueError("金額看不懂") from e
    if not v.is_finite() or v < 0 or v.as_tuple().exponent < -18:
        raise ValueError("金額不合理")
    return v


def read_answer(body):
    """只收完整、嚴格的一個 JSON 物件；截斷、重複鍵、夾雜文字都是壞票。"""
    try:
        choice, = body["choices"]
        if choice["finish_reason"] != "stop":
            return None
        def reject(_):
            raise ValueError("非有限數")
        answer = json.loads(choice["message"]["content"], object_pairs_hook=pairs, parse_constant=reject)
        return answer if type(answer) is dict else None
    except (KeyError, TypeError, ValueError, RecursionError):
        return None


class Ledger:
    def __init__(self, approved, log):
        self.approved, self.log = D(str(approved)), log
        self.paid, self.sends = D(0), {}  # 編號 -> [狀態, 最高價]

    @property
    def unsettled(self):
        return sum((most for state, most in self.sends.values() if state != "已結帳"), D(0))

    @property
    def spent(self):
        return self.paid + self.unsettled  # 保守：未結的全部當成已扣

    def move(self, send_id, event, amount=D(0), **more):
        old = self.sends.get(send_id, ["未送", D(0)])[0]
        if (old, event) not in LAW:
            raise Stop(f"法典不准：{old} 不能{event}")
        if event == "預留":
            self.sends[send_id] = ["未送", amount]
        elif event == "收據":
            self.paid += amount
        self.sends[send_id][0] = LAW[old, event]
        self.log(dict(send=send_id, event=event, usd=str(amount), paid=str(self.paid), unsettled=str(self.unsettled), **more))


def bound(prompt, prices):
    # 一個字元單位至少佔 1 個位元組，所以位元組數是輸入的上限；另加 256 給封裝
    return dict(input_bound=len(prompt.encode()) + 256, output_bound=OUTPUT_CAP, price_in=prices[0], price_out=prices[1], extra_bound=0)


def upper(prompt, prices):
    return allow(approved=0, spent=0, reserved=0, **bound(prompt, prices))[1]


def run(papers, approved, prices, send, log, sleep=time.sleep):
    """回傳 (收據, 帳, 停止原因)。send(body) 回傳 (狀態碼, 物件, 建議等幾秒) 或丟出例外。"""
    book, receipts, versions, generations = Ledger(approved, log), [], set(), set()
    try:
        if any(p <= 0 or p > cap for p, cap in zip(prices, PRICE_CAP)):
            raise Stop(f"單價和核准時不同：{prices}")
        if not 0 < book.approved <= 1:
            raise Stop(f"沒有核准，或核准額不對：{book.approved}")
        left, resent = sum(upper(q["prompt"], prices) for q in papers), 0
        for n, q in enumerate(papers, 1):
            most = upper(q["prompt"], prices)
            for attempt in range(1, 4):
                if book.spent + left > book.approved:
                    raise Stop(f"扣款煞車：已付 {book.paid}＋未結 {book.unsettled}＋剩下最高 {left}，超過核准 {book.approved}")
                if attempt > 1:
                    resent += 1
                    if resent > 15:
                        raise Stop("整場重送超過 15 次")
                sid = f"{n}-{attempt}"
                book.move(sid, "預留", most, ticket_sha=q["ticket_sha"])
                try:
                    status, body, wait = send(request_body(q["prompt"]))
                except Exception as e:  # 斷線、逾時
                    status, body, wait = None, dict(error=type(e).__name__), None
                log(dict(send=sid, event="原始回應", status=status, body=body))
                if status == 200:
                    break
                book.move(sid, "沒收據")
                if status is not None and status != 429 and status < 500:
                    raise Stop(f"第 {n} 份被拒絕（狀態 {status}），重送也沒用")
                sleep(min(300, max(20 * attempt, wait or 0)))
            else:
                raise Stop(f"第 {n} 份連送 3 次都沒收據")
            try:
                usage, generation = body["usage"], body["id"]
                cost = money(usage["cost"])
                if usage.get("is_byok") or type(generation) is not str or not generation or generation in generations:
                    raise ValueError("計費方式不對，或收據編號缺少、重複")
            except (KeyError, TypeError, ValueError, AttributeError) as e:
                book.move(sid, "沒收據")
                raise Stop(f"第 {n} 份的收據看不懂：{e}") from e
            generations.add(generation)
            book.move(sid, "收據", cost)
            left -= most
            receipts.append(dict({k: q[k] for k in ("id", "arm", "rep", "sha", "ticket_sha")}, model=MODEL, settings=SETTINGS_ID,
                                 usd=str(cost), answer=read_answer(body), served_model=body.get("model"), provider=body.get("provider"), generation=generation, send=sid))
            log(dict(receipts[-1], event="作答"))
            versions.add(str(body.get("model")))
            if cost > most:
                raise Stop(f"第 {n} 份實扣 {cost} 超過事先算的上限 {most}")
            if len(versions) != 1 or not MODEL_OK.fullmatch(str(body.get("model"))) or str(body.get("provider")).lower() != "openai":
                raise Stop(f"模型或供應商變了：{sorted(versions)}、{body.get('provider')}")
            if n == 20:
                try:
                    check(receipts)
                except ValueError as e:
                    raise Stop(f"前 20 份沒過：{e}") from e
        return receipts, book, None
    except Stop as e:
        return receipts, book, str(e)


def reverse_checks(receipts):
    """每次反向檢查都留下來，給日後研究小王最常在哪種假設上出錯。這裡不含揭曉結果。"""
    for r in receipts:
        if r["arm"] == "B":
            try:
                validate(r["answer"], "B")
                yield dict(id=r["id"], rep=r["rep"], ticket_sha=r["ticket_sha"], note=r["answer"]["note"], basis=r["answer"]["basis"], **r["answer"]["reverse"], **stress(r["answer"]))
            except (ValueError, TypeError, KeyError, ArithmeticError, AttributeError):
                yield dict(id=r["id"], rep=r["rep"], ticket_sha=r["ticket_sha"], invalid=True)


def seal(out, receipts, reason, book, real, total):
    """考完的真考卷才叫 responses.jsonl；停考叫 partial.jsonl，假考叫 fake.jsonl。"""
    main = "partial.jsonl" if reason or len(receipts) != total else "responses.jsonl" if real else "fake.jsonl"
    lines = lambda rows: "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows)
    (out / main).write_text(lines(receipts), encoding="utf8")
    (out / "reverse_checks.jsonl").write_text(lines(reverse_checks(receipts)), encoding="utf8")
    (out / "settings.json").write_text(json.dumps(dict(model=MODEL, settings_id=SETTINGS_ID, settings=SETTINGS, real=real, stopped=reason, receipts=len(receipts),
        sends=len(book.sends), unsettled_sends=sorted(k for k, v in book.sends.items() if v[0] != "已結帳"), paid_usd=str(book.paid), unsettled_usd=str(book.unsettled),
        approved_usd=str(book.approved)), ensure_ascii=False, indent=1), encoding="utf8")
    names = [main, "reverse_checks.jsonl", "settings.json", "ledger.jsonl"]
    sums = "".join(f"{hashlib.sha256((out / n).read_bytes()).hexdigest()}  {n}\n" for n in names)
    (out / "SHA256SUMS").write_text(sums, encoding="utf8")
    return main, sums


# ── 真的連網的部分 ──
def http(method, path, key, body=None, timeout=600):
    import requests
    r = requests.request(method, "https://openrouter.ai/api/v1" + path, headers={"Authorization": f"Bearer {key}"}, json=body, timeout=timeout)
    try:
        body = r.json()
    except ValueError:
        body = None
    try:
        wait = float(r.headers.get("Retry-After") or 0)
    except ValueError:
        wait = 0
    return r.status_code, body, wait


def live_prices(key):
    status, body, _ = http("GET", f"/models/{MODEL}/endpoints", key, timeout=60)
    rows = [e for e in body["data"]["endpoints"] if str(e.get("provider_name")).lower() == "openai"]
    if status != 200 or not rows:
        raise Stop("查不到 OpenAI 的單價")
    million = D(1000000)
    # 沒列快取寫入價時，用查過的 0.125 估。請求裡有 max_price，比它貴的端點（快速、區域版）不會被選到，所以只看買得起的
    p = [e["pricing"] for e in rows]
    p = [x for x in p if D(str(x["prompt"])) * million <= D("0.10") and D(str(x["completion"])) * million <= D("0.50")]
    if not p:
        raise Stop("OpenAI 漲價了，找不到 0.10／0.50 以內的端點")
    if any(D(str(x.get("request") or 0)) for x in p):
        raise Stop("多了每次請求的附加費")
    return (max(max(D(str(x["prompt"])), D(str(x.get("input_cache_write") or "0.000000125"))) for x in p) * million, max(D(str(x["completion"])) for x in p) * million)


def quota(key):
    status, body, _ = http("GET", "/key", key, timeout=60)
    if status != 200:
        raise Stop("查不到金鑰額度")
    left = body["data"].get("limit_remaining")
    return None if left is None else D(str(left))


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--out")
    p.add_argument("--real", action="store_true")
    p.add_argument("--approved-usd", default="0")
    p.add_argument("--preflight", action="store_true", help="只查單價和額度，不送考題，0 元")
    a = p.parse_args()
    papers = verified()
    if a.real or a.preflight:
        key = os.environ["OPENROUTER_API_KEY"]
        try:
            prices, left = live_prices(key), quota(key)
            need = sum(upper(q["prompt"], prices) for q in papers)
            approved = D(a.approved_usd)
        except (Stop, KeyError, TypeError, AttributeError, ArithmeticError) as e:
            raise SystemExit(f"查價失敗，0 元：{type(e).__name__} {e}")
        gaps = []
        if any(x <= 0 or x > cap for x, cap in zip(prices, PRICE_CAP)):
            gaps.append("單價和核准時不同")
        if not need <= approved <= 1:
            gaps.append(f"核准 {approved} 美元，全批最高要 {need}")
        if left is None:
            gaps.append("金鑰沒有設額度上限，無法確認會留 1 美元給正式小王")
        elif left < need + KEEP_FOR_XIAOWANG:
            gaps.append(f"金鑰剩 {left} 美元，要 {need + KEEP_FOR_XIAOWANG}（含留給正式小王的 1 美元）")
        print(f"查價，0 元：每百萬單位 輸入 {prices[0]}、輸出 {prices[1]}｜全批最高 {need} 美元｜金鑰剩 {left} 美元")
        print("可以開考" if not gaps else "還不能開考：" + "；".join(gaps))
        if a.preflight:
            return 0
        if gaps:
            raise SystemExit("沒有開考，0 元")
    if not a.out:
        p.error("要給 --out")
    out = Path(a.out)
    out.mkdir(parents=True)  # 已存在就報錯，絕不覆蓋
    ledger = (out / "ledger.jsonl").open("x", encoding="utf8")

    def log(row):
        line = json.dumps(row, ensure_ascii=False)
        ledger.write(line + "\n")
        ledger.flush()
        os.fsync(ledger.fileno())
        if a.real and row["event"] != "原始回應":  # 紀錄頁即時留底，中途被砍也查得到
            print("流水", line, flush=True)

    if a.real:
        send = lambda body: http("POST", "/chat/completions", key, body)
    else:
        from fake import Fake
        prices, send, approved = PRICE_CAP, Fake(), "1"
    receipts, book, reason = run(papers, approved, prices, send, log, sleep=time.sleep if a.real else lambda _: None)
    ledger.close()
    main_file, sums = seal(out, receipts, reason, book, a.real, len(papers))
    print("真的付費" if a.real else "假回應，0 元", f"｜收據 {len(receipts)}/{len(papers)}｜已付 {book.paid}｜未結 {book.unsettled}｜停止原因：{reason or '沒有，全部考完'}｜{main_file}")
    print(sums)
    return 1 if reason else 0


if __name__ == "__main__":
    raise SystemExit(main())
