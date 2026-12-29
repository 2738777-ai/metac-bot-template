"""小王同模型對照考：付費執行器。預設假回應，不連網、不扣款。

生命週期法典（引擎只能照這張表走；不在表上的轉換一律停）
  未送 --預留--> 已預留   先把這份的最高費用記進帳，才准送出
  已預留 --收據完整--> 已結帳   好票、壞票都照實扣款；壞票不補、不重抽
  已預留 --確定沒受理(429)--> 未送   沒有產生答案也沒有扣款，等一下再送同一份
  已預留 --查無扣款--> 未送   伺服器出錯或斷線：等一陣子，用金鑰的累計用量證明沒扣款，才准重送同一份
                        斷線的帳可能晚到，所以重送前先把那份的最高費用當成已花掉
                        同一份最多送 3 次，整場最多重送 15 次
  已預留 --其他任何情況--> 帳不明   整場停止，預留金額當成已花掉
紅線
  核准額沒填就是 0；最多 1 美元。每份最多結帳一次。帳不明就停。前 20 份壞票超過 1 張就停。
"""
import argparse, base64, gzip, hashlib, json, os, re, sys, time
from decimal import Decimal as D
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE / "runner"))
from budget import allow
from candidate import stress, validate, verified
from pilot import MODEL, check, pairs

LAW = {("未送", "預留"): "已預留", ("已預留", "收據"): "已結帳", ("已預留", "未受理"): "未送", ("已預留", "查無扣款"): "未送", ("已預留", "不明"): "帳不明"}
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
        self.spent = self.reserved = D(0)
        self.state = {}

    def move(self, ticket, event, amount=D(0)):
        old = self.state.get(ticket, "未送")
        if (old, event) not in LAW:
            raise Stop(f"法典不准：{old} 不能{event}")
        if event == "預留":
            self.reserved += amount
        elif event == "收據":
            self.reserved, self.spent = D(0), self.spent + amount
        elif event == "未受理":
            self.reserved = D(0)
        elif event == "查無扣款":
            self.reserved, self.spent = D(0), self.spent + amount
        elif event == "不明":
            self.reserved, self.spent = D(0), self.spent + self.reserved
        self.state[ticket] = LAW[old, event]
        self.log(dict(ticket_sha=ticket, event=event, usd=str(amount), spent=str(self.spent)))


def bound(prompt, prices):
    # 一個字元單位至少佔 1 個位元組，所以位元組數是輸入的上限；另加 256 給封裝
    return dict(input_bound=len(prompt.encode()) + 256, output_bound=OUTPUT_CAP, price_in=prices[0], price_out=prices[1], extra_bound=0)


def upper(prompt, prices):
    return allow(approved=0, spent=0, reserved=0, **bound(prompt, prices))[1]


def not_billed(meter, before, last, wait, sleep):
    """等一下再看累計用量：沒變，或只多了上一份晚到的帳，才算證明沒扣款。看不到、對不上都不算。"""
    sleep(wait)
    try:
        grown = meter() - before
    except Exception:
        return False
    return any(abs(grown - x) < D("0.0000001") for x in (D(0), last))


def run(papers, approved, prices, send, log, meter, sleep=time.sleep):
    """回傳 (收據, 帳, 停止原因)。send(body) 回傳 (狀態碼, 物件) 或丟出例外；meter() 回傳金鑰累計用量。"""
    book, receipts, versions = Ledger(approved, log), [], set()
    last, resent = D(0), 0
    try:
        if any(p <= 0 or p > cap for p, cap in zip(prices, PRICE_CAP)):
            raise Stop(f"單價和核准時不同：{prices}")
        rest = sum(upper(q["prompt"], prices) for q in papers)
        if not 0 < book.approved <= 1 or rest > book.approved:
            raise Stop(f"沒有核准，或核准額不夠：最高要 {rest}，核准 {book.approved}")
        for n, q in enumerate(papers, 1):
            ticket, most = q["ticket_sha"], upper(q["prompt"], prices)
            for attempt in range(3):
                if not allow(approved=book.approved, spent=book.spent, reserved=book.reserved, **bound(q["prompt"], prices))[0]:
                    raise Stop("扣款煞車：再送一份可能超過核准額")
                if attempt:
                    resent += 1
                    if resent > 15:
                        raise Stop("整場重送超過 15 次")
                try:
                    before = meter()
                except Exception as e:
                    raise Stop(f"看不到金鑰用量，不敢再送：{type(e).__name__}") from e
                book.move(ticket, "預留", most)
                try:
                    status, body = send(request_body(q["prompt"]))
                except Exception as e:  # 斷線、逾時
                    log(dict(ticket_sha=ticket, event="斷線", kind=type(e).__name__))
                    if not_billed(meter, before, last, 180, sleep):
                        book.move(ticket, "查無扣款", most)
                        continue
                    book.move(ticket, "不明")
                    raise Stop(f"第 {n} 份連線中斷，帳不明：{type(e).__name__}") from e
                log(dict(ticket_sha=ticket, event="原始回應", status=status, body=body))
                trace = type(body) is dict and (body.get("usage") or body.get("id"))
                if status == 429 and not trace:
                    book.move(ticket, "未受理")
                    sleep(20 * (attempt + 1))
                    continue
                if status >= 500 and not trace and not_billed(meter, before, last, 60, sleep):
                    book.move(ticket, "查無扣款")
                    continue
                break
            else:
                raise Stop(f"第 {n} 份連送 3 次都沒成功")
            try:
                usage = body["usage"]
                cost = money(usage["cost"])
                if status != 200 or usage.get("is_byok"):
                    raise ValueError("狀態或計費方式不對")
            except (KeyError, TypeError, ValueError) as e:
                book.move(ticket, "不明")
                raise Stop(f"第 {n} 份帳不明（狀態 {status}）") from e
            book.move(ticket, "收據", cost)
            last = cost
            receipts.append(dict({k: q[k] for k in ("id", "arm", "rep", "sha", "ticket_sha")}, model=MODEL, settings=SETTINGS_ID,
                                 usd=str(cost), answer=read_answer(body), served_model=body.get("model"), provider=body.get("provider"), generation=body.get("id")))
            versions.add(body.get("model"))
            if cost > most:
                raise Stop(f"第 {n} 份實扣 {cost} 超過事先算的上限 {most}")
            if len(versions) != 1 or not MODEL_OK.fullmatch(str(body.get("model"))) or str(body.get("provider")).lower() != "openai":
                raise Stop(f"模型或供應商變了：{sorted(map(str, versions))}、{body.get('provider')}")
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


def seal(out, receipts, reason, book, real):
    lines = lambda rows: "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows)
    (out / "responses.jsonl").write_text(lines(receipts), encoding="utf8")
    (out / "reverse_checks.jsonl").write_text(lines(reverse_checks(receipts)), encoding="utf8")
    (out / "settings.json").write_text(json.dumps(dict(model=MODEL, settings_id=SETTINGS_ID, settings=SETTINGS, real=real, receipts=len(receipts),
        spent_usd=str(book.spent), approved_usd=str(book.approved), stopped=reason), ensure_ascii=False, indent=1), encoding="utf8")
    names = ["responses.jsonl", "reverse_checks.jsonl", "settings.json", "ledger.jsonl"]
    sums = "".join(f"{hashlib.sha256((out / n).read_bytes()).hexdigest()}  {n}\n" for n in names)
    (out / "SHA256SUMS").write_text(sums)
    return sums


# ── 真的連網的部分 ──
def http(method, path, key, body=None, timeout=600):
    import requests
    r = requests.request(method, "https://openrouter.ai/api/v1" + path, headers={"Authorization": f"Bearer {key}"}, json=body, timeout=timeout)
    try:
        return r.status_code, r.json()
    except ValueError:
        return r.status_code, None


def live_prices(key):
    status, body = http("GET", f"/models/{MODEL}/endpoints", key, timeout=60)
    rows = [e for e in body["data"]["endpoints"] if str(e.get("provider_name")).lower() == "openai"]
    if status != 200 or not rows:
        raise Stop("查不到 OpenAI 的單價")
    million = D(1000000)
    # 請求裡有 max_price，比它貴的端點（快速、區域版）不會被選到，所以只看買得起的
    p = [e["pricing"] for e in rows]
    p = [x for x in p if D(str(x["prompt"])) * million <= D("0.10") and D(str(x["completion"])) * million <= D("0.50")]
    if not p:
        raise Stop("OpenAI 漲價了，找不到 0.10／0.50 以內的端點")
    if any(D(str(x.get("request") or 0)) for x in p):
        raise Stop("多了每次請求的附加費")
    return (max(max(D(str(x["prompt"])), D(str(x.get("input_cache_write") or 0))) for x in p) * million, max(D(str(x["completion"])) for x in p) * million)


def key_usage(key):
    status, body = http("GET", "/key", key, timeout=60)
    if status != 200:
        raise Stop("查不到金鑰用量")
    return D(str(body["data"]["usage"]))


def enough_left(key, need):
    status, body = http("GET", "/key", key, timeout=60)
    if status != 200:
        raise Stop("查不到金鑰額度")
    left = body["data"].get("limit_remaining")
    if left is not None and D(str(left)) < need + KEEP_FOR_XIAOWANG:
        raise Stop(f"金鑰今天剩 {left} 美元，不夠考試再加留給小王的 1 美元")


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
            prices = live_prices(key)
            need = sum(upper(q["prompt"], prices) for q in papers)
            enough_left(key, need)
            if any(x <= 0 or x > cap for x, cap in zip(prices, PRICE_CAP)) or not need <= D(a.approved_usd) <= 1:
                raise Stop(f"單價 {prices[0]}／{prices[1]}，全批最高 {need}，核准 {a.approved_usd}：不能開考")
        except (Stop, KeyError, TypeError, ArithmeticError) as e:
            raise SystemExit(f"開考前就停，0 元：{type(e).__name__} {e}")
        print(f"開考前檢查通過：單價 {prices[0]}／{prices[1]}，全批最高 {need} 美元，核准 {a.approved_usd} 美元")
        if a.preflight:
            return 0
    if not a.out:
        p.error("要給 --out")
    out = Path(a.out)
    out.mkdir(parents=True)  # 已存在就報錯，絕不覆蓋
    ledger = (out / "ledger.jsonl").open("x", encoding="utf8")

    def log(row):
        ledger.write(json.dumps(row, ensure_ascii=False) + "\n")
        ledger.flush()
        os.fsync(ledger.fileno())

    if a.real:
        send = lambda body: http("POST", "/chat/completions", key, body)
        meter = lambda: key_usage(key)
        approved = a.approved_usd
    else:
        from fake import Fake
        prices, send, approved = PRICE_CAP, Fake(), "1"
        meter = send.meter
    receipts, book, reason = run(papers, approved, prices, send, log, meter, sleep=time.sleep if a.real else lambda _: None)
    ledger.close()
    sums = seal(out, receipts, reason, book, a.real)
    print("真的付費" if a.real else "假回應，0 元", f"｜收據 {len(receipts)}/320｜帳上 {book.spent} 美元｜停止原因：{reason or '沒有，全部考完'}")
    print(sums)
    if a.real:  # 紀錄頁也留一份封存內容，不必下載附件就能對帳
        blob = base64.b64encode(gzip.compress((out / "responses.jsonl").read_bytes(), mtime=0)).decode()
        print("封存開始")
        for i in range(0, len(blob), 1000):
            print(blob[i:i + 1000])
        print("封存結束")
    return 1 if reason else 0


if __name__ == "__main__":
    raise SystemExit(main())
