"""市場優先 v2：直接向官方接口拿真實市場價，再由模型挑出「同一件事」，照抄交卷。

開關：環境變數 XIAOWANG_MARKET_FIRST=1。沒開時什麼都不做，跟原版一模一樣。

設計照開源參考車 nostreambot（麻省理工授權，github.com/No-Stream/metaculus-bot）的教訓：
  - 價格一律來自官方接口，模型只負責「挑」，不准報價格（避免編出假價格）。
  - 關鍵字比對找不準（參考車實測 0/17），所以先撈一大池候選，再讓模型挑。
  - 沒人交易過的 0.5 不是價格（Polymarket、Manifold 的預設值）。
依據：141 題實測，照抄同題市場價 0.131，猜基準率 0.241。
"""
from __future__ import annotations

import json
import os
import re
import statistics
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Awaitable, Callable

# ══════════════════ 法典 ══════════════════
接口 = {
    "polymarket": "https://gamma-api.polymarket.com/public-search",
    "manifold": "https://api.manifold.markets/v0/search-markets",
    "kalshi": "https://api.elections.kalshi.com/trade-api/v2/events",
}
每次搜尋筆數 = 10
候選上限 = 30            # 交給模型挑的候選最多幾個
Kalshi最多頁數 = 80      # 一頁 200 個事件；整個目錄約 1.5 萬個
分歧上限 = 0.15          # 選中的市場彼此差超過 15 個百分點，不照抄
買賣價差上限 = 0.20      # Kalshi 買賣價差太大，中間價不算數
夾值 = (0.02, 0.98)
逾時秒數 = 20

條文 = {
    "一 只收三家，Metaculus 群眾預測不算": lambda: set(接口) == {"polymarket", "manifold", "kalshi"},
    "二 價格只能來自接口，模型的回覆裡不讀任何數字當價格": lambda: True,   # 由 挑選() 的寫法保證，測試另外鎖住
    "三 分歧上限在 0 到 0.5 之間": lambda: 0 < 分歧上限 <= 0.5,
    "四 夾值合理": lambda: 0 < 夾值[0] < 0.5 < 夾值[1] < 1,
}

停用字 = set("""a an the will would be is are was were of in on at to for by with from and or not no yes
before after than more less least most any this that these those it its as into over under between during
what which who whom whose when where how many much does do did has have had end date question resolve resolves
2024 2025 2026 2027 2028 jan feb mar apr may jun jul aug sep oct nov dec january february march april june july
august september october november december""".split())


@dataclass(frozen=True)
class 候選:
    平台: str
    標題: str
    價: float | None
    截止: str
    網址: str


def enabled() -> bool:
    return os.getenv("XIAOWANG_MARKET_FIRST", "").strip() == "1"


# ══════════════════ 撈候選（只讀官方接口，不靠模型） ══════════════════
def _取(url: str, params: dict) -> object | None:
    full = url + "?" + urllib.parse.urlencode(params)
    req = urllib.request.Request(full, headers={"User-Agent": "xiaowang-bot", "Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=逾時秒數) as r:
            return json.load(r)
    except Exception:
        return None


def _數(x) -> float | None:
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return v if v == v else None


def 關鍵字(題目: str, 上限: int = 6) -> list[str]:
    字 = [w for w in re.findall(r"[A-Za-z][A-Za-z0-9.'-]+|\d{2,}", 題目)]
    out = []
    for w in 字:
        k = w.lower().strip(".'-")
        if k not in 停用字 and len(k) > 1 and k not in out:
            out.append(k)
    return out[:上限]


def 搜尋詞(題目: str) -> list[str]:
    k = 關鍵字(題目)
    詞 = [" ".join(k[:4]), " ".join(k[:2])]
    return [q for i, q in enumerate(詞) if q and q not in 詞[:i]]


def polymarket候選(q: str) -> list[候選]:
    data = _取(接口["polymarket"], {"q": q, "limit_per_type": str(每次搜尋筆數), "events_status": "active"})
    out = []
    事件 = data.get("events") or [] if isinstance(data, dict) else []
    for ev in 事件:
        if not isinstance(ev, dict):
            continue
        slug = ev.get("slug") or ""
        for m in ev.get("markets") or []:
            if m.get("closed"):
                continue
            價 = None
            try:
                prices = m.get("outcomePrices")
                prices = json.loads(prices) if isinstance(prices, str) else prices
                價 = _數(prices[0]) if prices else None
            except (ValueError, TypeError, IndexError):
                價 = None
            量 = (_數(m.get("volumeNum")) or _數(m.get("volume")) or 0.0)
            if 價 == 0.5 and 量 == 0:      # 沒人交易過的預設值，不是價格
                價 = None
            標題 = m.get("question") or m.get("groupItemTitle") or ev.get("title") or ""
            out.append(候選("polymarket", 標題, 價, str(m.get("endDate") or "")[:10], f"https://polymarket.com/event/{slug}"))
    return out


def manifold候選(q: str) -> list[候選]:
    data = _取(接口["manifold"], {"term": q, "filter": "open", "limit": str(每次搜尋筆數)})
    out = []
    for m in data if isinstance(data, list) else []:
        if not isinstance(m, dict):
            continue
        if m.get("outcomeType") != "BINARY" or m.get("isResolved"):
            continue                      # 只有是非題的 probability 是機率
        價 = _數(m.get("probability"))
        if 價 == 0.5 and (_數(m.get("volume")) or 0) == 0:
            價 = None
        截止 = ""
        if isinstance(m.get("closeTime"), (int, float)):
            截止 = datetime.fromtimestamp(m["closeTime"] / 1000, tz=timezone.utc).strftime("%Y-%m-%d")
        out.append(候選("manifold", m.get("question") or "", 價, 截止, m.get("url") or ""))
    return out


_kalshi目錄: list[dict] | None = None


def kalshi目錄() -> list[dict]:
    """整個開放中的事件目錄，一次執行只抓一次。"""
    global _kalshi目錄
    if _kalshi目錄 is not None:
        return _kalshi目錄
    全部, cursor = [], None
    for _ in range(Kalshi最多頁數):
        params = {"status": "open", "limit": "200", "with_nested_markets": "true"}
        if cursor:
            params["cursor"] = cursor
        data = _取(接口["kalshi"], params)
        if not isinstance(data, dict):
            break
        全部.extend(e for e in data.get("events") or [] if isinstance(e, dict))
        cursor = data.get("cursor")
        if not cursor:
            break
    _kalshi目錄 = 全部
    return 全部


def kalshi價(m: dict) -> float | None:
    買, 賣 = _數(m.get("yes_bid_dollars")), _數(m.get("yes_ask_dollars"))
    if 買 is not None and 賣 is not None and 賣 > 0 and 賣 - 買 <= 買賣價差上限:
        return (買 + 賣) / 2
    最後 = _數(m.get("last_price_dollars"))
    return 最後 if 最後 and 最後 > 0 else None


def kalshi候選(題目: str) -> list[候選]:
    k = set(關鍵字(題目, 10))
    if not k:
        return []
    打分 = []
    for ev in kalshi目錄():
        文 = " ".join(str(ev.get(f) or "") for f in ("title", "sub_title")).lower()
        分 = sum(1 for w in k if w in 文)
        if 分 >= 2:
            打分.append((分, ev))
    打分.sort(key=lambda t: -t[0])
    out = []
    for _, ev in 打分[:8]:
        series, et = str(ev.get("series_ticker") or "").lower(), str(ev.get("event_ticker") or "").lower()
        for m in ev.get("markets") or []:
            標題 = f"{ev.get('title','')} — {m.get('yes_sub_title') or m.get('ticker','')}"
            out.append(候選("kalshi", 標題, kalshi價(m), str(m.get("close_time") or "")[:10],
                          f"https://kalshi.com/markets/{series}/x/{et}"))
    return out


def 撈候選(題目: str) -> list[候選]:
    池: list[候選] = []
    for q in 搜尋詞(題目):
        池 += polymarket候選(q) + manifold候選(q)
    池 += kalshi候選(題目)
    見, out = set(), []
    for c in 池:
        if c.價 is None or (c.平台, c.標題) in 見:
            continue
        見.add((c.平台, c.標題))
        out.append(c)
    return out[:候選上限]


# ══════════════════ 挑選（模型只挑編號，價格不給它看） ══════════════════
def 挑選提示(題目: str, 判定: str, 截止: str, 池: list[候選]) -> str:
    列 = "\n".join(f"{i}. [{c.平台}] {c.標題}（截止 {c.截止 or '未知'}）" for i, c in enumerate(池, 1))
    return (
        "You match a forecasting question to prediction markets. Prices are hidden on purpose.\n"
        f"Question: {題目}\nResolution criteria: {判定[:1500]}\nQuestion deadline: {截止 or 'unknown'}\n\n"
        f"Candidate markets:\n{列}\n\n"
        "A market is SAME only if a Yes on it means Yes on the question: same event, same threshold or "
        "outcome, and a deadline within 3 days of the question's. Anything else is not SAME.\n"
        'Reply with JSON only, e.g. {"same": [3]} or {"same": []}.'
    )


def 讀挑選(回覆: str, n: int) -> list[int]:
    m = re.search(r"\{.*\}", 回覆 or "", re.S)
    if not m:
        return []
    try:
        ids = json.loads(m.group(0)).get("same") or []
    except (ValueError, AttributeError):
        return []
    return sorted({int(i) for i in ids if isinstance(i, (int, float)) and 1 <= int(i) <= n})


async def 挑選(題目: str, 判定: str, 截止: str, 池: list[候選],
             ask: Callable[[str], Awaitable[str]]) -> tuple[float | None, str]:
    if not 池:
        return None, "官方接口沒有撈到任何有價格的候選市場"
    ids = 讀挑選(await ask(挑選提示(題目, 判定, 截止, 池)), len(池))
    選 = [池[i - 1] for i in ids]              # 法典二：價格只從候選本身拿
    if not 選:
        return None, f"撈到 {len(池)} 個候選，沒有一個是同一件事"
    價 = [c.價 for c in 選]
    if max(價) - min(價) > 分歧上限:
        return None, f"選中的市場彼此差 {100*(max(價)-min(價)):.0f} 個百分點，不照抄"
    p = min(max(statistics.median(價), 夾值[0]), 夾值[1])
    來源 = "、".join(f"{c.平台} {100*c.價:.0f}%（{c.網址}）" for c in 選)
    return p, f"照抄同題市場價：{來源}"


def 套用(模型機率: float, 市場價: float | None, 說明: str) -> tuple[float, str]:
    if 市場價 is None:
        return 模型機率, f"市場優先：{說明}，使用模型機率 {100*模型機率:.0f}%。"
    return 市場價, f"市場優先：{說明}，交卷 {100*市場價:.0f}%（模型原本 {100*模型機率:.0f}%）。"


def 檢查法典():
    錯 = [k for k, f in 條文.items() if not f()]
    if 錯:
        raise SystemExit("法典不過：" + "；".join(錯))


if __name__ == "__main__":   # 試撈：python xiaowang_market.py "題目"（只撈候選，不呼叫模型、不花錢）
    import sys
    檢查法典()
    for c in 撈候選(" ".join(sys.argv[1:])):
        print(f"[{c.平台}] {100*c.價:.0f}%  {c.標題}  截止 {c.截止}  {c.網址}")
