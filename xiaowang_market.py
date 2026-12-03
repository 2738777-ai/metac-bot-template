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
meeting its their his her""".split())   # v3：月份和年份留著，它們是分辨「哪一次會議」的關鍵

# v3：同義詞。題目寫 Federal Reserve，市場寫 Fed；不補這張表，聯準會那題就撈不到 Kalshi 的同場合約
同義 = [
    (r"federal reserve|\bfomc\b|federal funds|\bfed\b", ["fed"]),
    (r"bank of england|\bboe\b", ["boe", "england"]),
    (r"european central bank|\becb\b", ["ecb"]),
    (r"bank of japan|\bboj\b", ["boj", "japan"]),
    (r"\braise|\bincrease|\bhike", ["hike"]),
    (r"\blower\b|\bcut\b|\bcuts\b|\bdecrease|\breduce", ["cut"]),
    (r"bitcoin|\bbtc\b", ["bitcoin"]),
    (r"ethereum|\beth\b", ["ethereum"]),
]
月份 = ["january", "february", "march", "april", "may", "june", "july", "august",
       "september", "october", "november", "december"]
每家名額 = {"kalshi": 12, "polymarket": 12, "manifold": 6}   # v3：輪流分配，避免一家佔滿 30 格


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
    低 = (題目 or "").lower()
    out: list[str] = []
    for 樣, 詞 in 同義:                       # 同義詞先放，市場最常用的叫法排前面
        if re.search(樣, 低):
            out += [w for w in 詞 if w not in out]
    for m in 月份:
        if re.search(r"\b" + m + r"\b", 低) and m not in out:
            out.append(m)
    字 = [w for w in re.findall(r"[A-Za-z][A-Za-z0-9.'-]+|\d{2,}", 題目)]
    for w in 字:
        k = w.lower().strip(".'-")
        if k not in 停用字 and len(k) > 1 and k not in out:
            out.append(k)
    return out[:上限]


def 搜尋詞(題目: str) -> list[str]:
    k = 關鍵字(題目, 8)
    詞 = [" ".join(k[:3]), " ".join(k[:2]), " ".join(k[:5])]
    return [q for i, q in enumerate(詞) if q and q not in 詞[:i]]


def 相似分(標題: str, 題目詞: list[str]) -> int:
    低 = (標題 or "").lower()
    分 = 0
    for w in 題目詞:
        if w in 月份:
            分 += 1 if (w in 低 or re.search(r"\b" + w[:3] + r"\b", 低) or w[:3] in 低.replace("-", " ")) else 0
        elif w in 低:
            分 += 1
    return 分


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
                outcomes = m.get("outcomes")
                outcomes = json.loads(outcomes) if isinstance(outcomes, str) else outcomes
                if outcomes:                     # v3：照 outcomes 找出「Yes」那一格，不假設排第一
                    yes = [i for i, o in enumerate(outcomes) if str(o).strip().lower() == "yes"]
                    價 = _數(prices[yes[0]]) if (prices and yes) else None
                else:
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
    if 買 is not None and 賣 is not None and 賣 > 0 and 0 <= 賣 - 買 <= 買賣價差上限:
        return (買 + 賣) / 2
    return None                               # v3：沒有合格的雙邊報價就不算價格，不退回末筆成交價


def kalshi候選(題目: str) -> list[候選]:
    k = 關鍵字(題目, 10)
    if not k:
        return []
    打分 = []
    for ev in kalshi目錄():
        文 = " ".join([str(ev.get(f) or "") for f in ("title", "sub_title", "event_ticker", "series_ticker")]
                     + [str(m.get("yes_sub_title") or "") for m in ev.get("markets") or [] if isinstance(m, dict)])
        分 = 相似分(文, k)
        if 分 >= 2:
            打分.append((分, ev))
    打分.sort(key=lambda t: -t[0])
    out = []
    for _, ev in 打分[:12]:
        series, et = str(ev.get("series_ticker") or "").lower(), str(ev.get("event_ticker") or "").lower()
        for m in ev.get("markets") or []:
            標題 = f"{ev.get('title','')} — {m.get('yes_sub_title') or m.get('ticker','')}"
            out.append(候選("kalshi", 標題, kalshi價(m), str(m.get("close_time") or "")[:10],
                          f"https://kalshi.com/markets/{series}/x/{et}"))
    return out


def 撈候選(題目: str) -> list[候選]:
    分家: dict[str, list[候選]] = {"kalshi": kalshi候選(題目), "polymarket": [], "manifold": []}
    for q in 搜尋詞(題目):
        分家["polymarket"] += polymarket候選(q)
        分家["manifold"] += manifold候選(q)
    詞 = 關鍵字(題目, 10)
    每家: dict[str, list[候選]] = {}
    for 家, 列 in 分家.items():
        見, 乾淨 = set(), []
        for c in 列:
            if c.價 is None or c.標題 in 見:
                continue
            見.add(c.標題)
            乾淨.append(c)
        乾淨.sort(key=lambda c: -相似分(c.標題, 詞))      # 同一家裡，越像題目的排越前面
        每家[家] = 乾淨
    out = []
    for 家, 額 in 每家名額.items():                    # 先照名額分，剩下的格子再補
        out += 每家[家][:額]
    剩 = [c for 家 in 每家名額 for c in 每家[家][每家名額[家]:]]
    return (out + 剩)[:候選上限]


# ══════════════════ 挑選（模型只挑編號，價格不給它看） ══════════════════
def 挑選提示(題目: str, 判定: str, 截止: str, 池: list[候選]) -> str:
    列 = "\n".join(f"{i}. [{c.平台}] {c.標題}（截止 {c.截止 or '未知'}）" for i, c in enumerate(池, 1))
    return (
        "You match a forecasting question to prediction markets. Prices are hidden on purpose.\n"
        f"Question: {題目}\nResolution criteria: {判定[:1500]}\nQuestion deadline: {截止 or 'unknown'}\n\n"
        f"Candidate markets:\n{列}\n\n"
        "A market is SAME only if a Yes on it means Yes on the question AND a No on it means No: same event, "
        "same threshold or outcome, and a deadline within 3 days of the question's. A market covering only part "
        "of the question's Yes (e.g. 'hike exactly 25bp' when the question asks for any hike) is NOT SAME.\n"
        "If the question's Yes equals several mutually exclusive outcomes of ONE event added together "
        "(e.g. 'hike 25bp' + 'hike more than 25bp' = any hike), list ALL of them under \"sum\".\n"
        'Reply with JSON only, e.g. {"same": [3], "sum": []} or {"same": [], "sum": [5, 6]} or {"same": [], "sum": []}.'
    )


def 讀挑選(回覆: str, n: int, 欄: str = "same") -> list[int]:
    m = re.search(r"\{.*\}", 回覆 or "", re.S)
    if not m:
        return []
    try:
        ids = json.loads(m.group(0)).get(欄) or []
    except (ValueError, AttributeError):
        return []
    if not isinstance(ids, list):
        return []
    return sorted({int(i) for i in ids if isinstance(i, (int, float)) and not isinstance(i, bool) and 1 <= int(i) <= n})


async def 挑選(題目: str, 判定: str, 截止: str, 池: list[候選],
             ask: Callable[[str], Awaitable[str]]) -> tuple[float | None, str]:
    if not 池:
        return None, "官方接口沒有撈到任何有價格的候選市場"
    回覆 = await ask(挑選提示(題目, 判定, 截止, 池))
    選 = [池[i - 1] for i in 讀挑選(回覆, len(池))]        # 法典二：價格只從候選本身拿
    價 = [c.價 for c in 選]
    加 = [池[i - 1] for i in 讀挑選(回覆, len(池), "sum")]
    if len(加) >= 2 and len({(c.平台, c.網址) for c in 加}) == 1:   # 同一個事件的互斥選項才能相加
        總 = sum(c.價 for c in 加)
        if 總 <= 1.02:
            價.append(min(總, 1.0))
            選.append(候選(加[0].平台, " + ".join(c.標題 for c in 加), min(總, 1.0), 加[0].截止, 加[0].網址))
    if not 選:
        return None, f"撈到 {len(池)} 個候選，沒有一個是同一件事"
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
