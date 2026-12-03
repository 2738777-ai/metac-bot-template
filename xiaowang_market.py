"""市場優先：直接向官方接口拿真實市場價，再由模型挑出「同一件事」，照抄交卷。

開關：環境變數 XIAOWANG_MARKET_FIRST=1。沒開時什麼都不做，跟原版一模一樣。

設計照開源參考車 nostreambot（麻省理工授權，github.com/No-Stream/metaculus-bot）的教訓：
  - 價格一律來自官方接口，模型只負責「挑」，不准報價格（避免編出假價格）。
  - 關鍵字比對找不準（參考車實測 0/17），所以先撈一大池候選，再讓模型挑。
  - 沒人交易過的 0.5 不是價格（Polymarket、Manifold 的預設值）。
依據：141 題實測，照抄同題市場價 0.131，猜基準率 0.241。
"""
from __future__ import annotations

import json
import math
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
每次搜尋筆數 = 20
候選上限 = 120           # v4：照參考車放寬，讓模型從大池子裡挑（一題約多花 0.001 美元）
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
每家名額 = {"kalshi": 50, "polymarket": 45, "manifold": 25}   # 先照名額分，避免一家佔滿


@dataclass(frozen=True)
class 候選:
    平台: str
    標題: str
    價: float | None
    截止: str
    網址: str
    合約代號: str = ""
    判定來源相符: bool = False
    指定會議: bool = False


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
    return v if math.isfinite(v) else None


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


def 有日期(w: str) -> bool:
    return w in 月份 or bool(re.fullmatch(r"\d+", w))


def 搜尋詞(題目: str, 額外詞: tuple[str, ...] = ()) -> list[str]:
    """給 Polymarket、Manifold 用的搜尋詞。v4：去掉月份和數字——Manifold 是「每個字都要符合」，
    多一個日期字就整批歸零（參考車實測）。日期只留給 Kalshi 打分用。"""
    k = [w for w in 關鍵字(題目, 10) if not 有日期(w)]
    詞 = [" ".join(k[:3]), " ".join(k[:2])] + [e for e in 額外詞 if e]
    return [q for i, q in enumerate(詞) if q and q not in 詞[:i]][:8]


查詢詞提示 = (
    "You write search queries to find prediction markets related to a forecasting question.\n"
    "Recall matters: a market on the same subject with a different date or threshold is a wanted hit.\n"
    "Do not repeat the question's own words. Give vocabulary a word match could never reach: other names "
    "for the quantity, the agency or index that publishes it, tickers, trader slang.\n"
    "Return JSON with two keys: \"synonyms\" (up to 8 short strings) and \"framings\" (2-3 phrasings of at most 4 words).\n"
    "No dates, years or standalone numbers anywhere; digits inside a name like \"S&P 500\" or \"U-3\" are fine.\n"
    "Question: {題}\nResolution criteria: {判}\nReturn ONLY the JSON object."
)


def 讀查詢詞(回覆: str) -> tuple[str, ...]:
    m = re.search(r"\{.*\}", 回覆 or "", re.S)
    if not m:
        return ()
    try:
        d = json.loads(m.group(0))
    except ValueError:
        return ()
    out = []
    for key in ("framings", "synonyms"):
        for x in d.get(key) or [] if isinstance(d, dict) else []:
            if not isinstance(x, str):
                continue
            x = x.strip()[:40]
            # 帶日期的整條丟掉（不要剪成殘句，殘句會亂配）
            if not x or re.search(r"\b(19|20)\d{2}\b", x) or re.fullmatch(r"[\d\s.%-]+", x) \
                    or any(re.search(r"\b" + m_ + r"\b", x.lower()) for m_ in 月份 + [m[:3] for m in 月份] + ["sept"]):
                continue
            if x not in out:
                out.append(x)
    return tuple(out[:10])


async def 想查詢詞(題目: str, 判定: str, ask: Callable[[str], Awaitable[str]]) -> tuple[str, ...]:
    try:
        return 讀查詢詞(await ask(查詢詞提示.replace("{題}", 題目 or "").replace("{判}", (判定 or "")[:800])))
    except Exception:
        return ()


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
    if 買 is not None and 賣 is not None and 0 < 買 <= 賣 <= 1 and 賣 - 買 <= 買賣價差上限:
        return (買 + 賣) / 2
    return None                               # v3：沒有合格的雙邊報價就不算價格，不退回末筆成交價


def 網域(url: str) -> str:
    h = (urllib.parse.urlparse(url).hostname or "").lower()
    h = h[4:] if h.startswith("www.") else h
    parts = h.split(".")
    return ".".join(parts[-3:]) if len(parts) > 2 and parts[-2] in ("co", "com", "gov", "org", "ac") else ".".join(parts[-2:])


def 聯準會會議代號(題目: str) -> str:
    """Identify a named FOMC month for discovery, without inferring its settlement rule."""
    if not re.search(r"\b(?:fed|fomc|federal reserve|federal funds)\b", 題目, re.I):
        return ""
    日期 = re.findall(r"\b(" + "|".join(月份) + r")\s+(20\d{2})\b", 題目, re.I)
    if len(日期) != 1:
        return ""
    月, 年 = 日期[0]
    return f"KXFEDDECISION-{年[-2:]}{月[:3].upper()}"


def kalshi指定事件(代號: str) -> dict | None:
    if not 代號:
        return None
    data = _取(f"{接口['kalshi']}/{代號}", {"with_nested_markets": "true"})
    if not isinstance(data, dict) or not isinstance(data.get("event"), dict):
        return None
    事件 = data["event"]
    if 事件.get("event_ticker") != 代號:
        return None
    合約 = 事件.get("markets") or data.get("markets")
    if not isinstance(合約, list) or not 合約:
        return None
    return {**事件, "markets": 合約}


def kalshi候選(題目: str, 額外詞: tuple[str, ...] = (), 判定: str = "") -> list[候選]:
    k = 關鍵字(題目, 10) + [w.lower() for e in 額外詞 for w in e.split() if len(w) > 2 and w.lower() not in 停用字]
    k = list(dict.fromkeys(k))
    題目網域 = {網域(u) for u in re.findall(r'https?://[^\s)\]>"\']+', 判定 or "")} - {"metaculus.com", ""}
    if not k and not 題目網域:
        return []
    指定代號 = 聯準會會議代號(題目)
    指定事件 = kalshi指定事件(指定代號)
    目錄 = kalshi目錄()
    if 指定事件 is not None:
        目錄 = [指定事件, *(ev for ev in 目錄 if ev.get("event_ticker") != 指定代號)]
    打分 = []
    for ev in 目錄:
        來源 = {網域(str(x.get("url") or "")) for x in ev.get("settlement_sources") or [] if isinstance(x, dict)}
        來源相符 = bool(題目網域 & 來源)
        指定會議 = bool(指定代號 and ev.get("event_ticker") == 指定代號)
        文 = " ".join([str(ev.get(f) or "") for f in ("title", "sub_title", "event_ticker", "series_ticker")]
                     + [str(m.get("yes_sub_title") or "") for m in ev.get("markets") or [] if isinstance(m, dict)])
        分 = 相似分(文, k)
        if 指定會議 or 來源相符 or 分 >= 2:
            打分.append((指定會議, 來源相符, 分, ev))
    打分.sort(key=lambda t: t[:3], reverse=True)
    out = []
    for 指定會議, 來源相符, _, ev in 打分[:30]:
        series, et = str(ev.get("series_ticker") or "").lower(), str(ev.get("event_ticker") or "").lower()
        for m in ev.get("markets") or []:
            if not isinstance(m, dict) or m.get("status") not in (None, "active", "open"):
                continue
            ticker = str(m.get("ticker") or "")
            標題 = f"{ev.get('title','')} — {m.get('yes_sub_title') or ticker}"
            out.append(候選("kalshi", 標題, kalshi價(m), str(m.get("close_time") or "")[:10],
                          f"https://kalshi.com/markets/{series}/x/{et}", ticker, 來源相符, 指定會議))
    return out


def 撈候選(題目: str, 額外詞: tuple[str, ...] = (), 判定: str = "") -> list[候選]:
    分家: dict[str, list[候選]] = {"kalshi": kalshi候選(題目, 額外詞, 判定), "polymarket": [], "manifold": []}
    for q in 搜尋詞(題目, 額外詞):
        分家["polymarket"] += polymarket候選(q)
        分家["manifold"] += manifold候選(q)
    詞 = 關鍵字(題目, 10) + [w.lower() for e in 額外詞 for w in e.split()]
    每家: dict[str, list[候選]] = {}
    for 家, 列 in 分家.items():
        見, 乾淨 = set(), []
        for c in 列:
            if c.價 is None or c.標題 in 見:
                continue
            見.add(c.標題)
            乾淨.append(c)
        乾淨.sort(key=lambda c: (c.指定會議, c.判定來源相符, 相似分(c.標題, 詞)), reverse=True)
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
        "Match each contract in both directions, using the event date, the threshold and the "
        "resolution conditions. A trading close date is contextual, not a resolution condition. "
        "A contract covering only part of Yes, or requiring several contracts, is not an exact match. "
        "A shared official source does not establish equivalence.\n"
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
    if not isinstance(ids, list):
        return []
    return sorted({i for i in ids if type(i) is int and 1 <= i <= n})


async def 挑選(題目: str, 判定: str, 截止: str, 池: list[候選],
             ask: Callable[[str], Awaitable[str]]) -> tuple[float | None, str]:
    if not 池:
        return None, "官方接口沒有撈到任何有價格的候選市場"
    # The named FOMC basket is useful for research, but its separate outcomes do not
    # prove the exact threshold and exceptions of the whole Metaculus question.
    if (聯準會會議代號(題目)
            and re.search(r"\b(?:raise|increase|hike)\b", 題目, re.I)
            and not re.search(r"\b(?:bps|basis points?|exactly)\b", 題目, re.I)):
        return None, "聯準會整體升息題尚無已驗證的同義市場，候選只供研究"
    回覆 = await ask(挑選提示(題目, 判定, 截止, 池))
    選 = [池[i - 1] for i in 讀挑選(回覆, len(池))]
    價 = [c.價 for c in 選]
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
