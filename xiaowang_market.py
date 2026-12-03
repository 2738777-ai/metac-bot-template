"""市場優先：研究找到同一件事的預測市場價，就照抄市場價交卷。

開關：環境變數 XIAOWANG_MARKET_FIRST=1。沒開時，研究提示和交卷機率都跟原版一模一樣。
依據：141 題實測，照抄同題市場價 0.131，猜基準率 0.241；有市場時模型加不了分。
"""
from __future__ import annotations

import os
import re
import statistics
from dataclasses import dataclass
from datetime import date
from urllib.parse import urlparse

# ══ 法典 ══
平台網域 = {  # 只收這三家；Metaculus 群眾預測比賽期間看不到，也不准用
    "kalshi": ("kalshi.com",),
    "polymarket": ("polymarket.com",),
    "manifold": ("manifold.markets",),
}
最舊天數 = 3          # 市場價最多是 3 天前的
分歧上限 = 0.15       # 兩個市場差超過 15 個百分點，算互相矛盾，不照抄
夾值 = (0.02, 0.98)

研究指示 = (
    "\n\nMarket check: search Kalshi, Polymarket and Manifold for a market on this same event. "
    "Do not use Metaculus community predictions. "
    "End your rundown with one line per market you actually opened, exactly in this form:\n"
    "MARKET | platform | yes price in percent | YYYY-MM-DD of the price | same_terms=yes or no | url\n"
    "Write same_terms=yes only if the market's resolution criteria and deadline match this question. "
    "If you found none, write exactly: MARKET | none"
)

_行 = re.compile(
    r"^\s*MARKET\s*\|\s*(?P<平台>[^|]+?)\s*\|\s*(?P<價>[0-9]+(?:\.[0-9]+)?)\s*%?\s*\|\s*"
    r"(?P<日>\d{4}-\d{2}-\d{2})\s*\|\s*same_terms\s*=\s*(?P<同>yes|no)\s*\|\s*(?P<網址>\S+)\s*$",
    re.I | re.M,
)


@dataclass(frozen=True)
class 報價:
    平台: str
    價: float
    日: date
    同條件: bool
    網址: str


def enabled() -> bool:
    return os.getenv("XIAOWANG_MARKET_FIRST", "").strip() == "1"


def add_research(prompt: str) -> str:
    return prompt + 研究指示 if enabled() else prompt


def 讀報價(研究: str) -> list[報價]:
    out = []
    for m in _行.finditer(研究 or ""):
        try:
            日 = date.fromisoformat(m["日"])
        except ValueError:
            continue
        out.append(報價(m["平台"].strip().lower(), float(m["價"]) / 100, 日, m["同"].lower() == "yes", m["網址"]))
    return out


def 合格(q: 報價, 今天: date) -> bool:
    網域 = (urlparse(q.網址).hostname or "").lower()
    return (
        q.平台 in 平台網域
        and any(網域 == d or 網域.endswith("." + d) for d in 平台網域[q.平台])
        and 0.0 <= q.價 <= 1.0
        and q.同條件
        and 0 <= (今天 - q.日).days <= 最舊天數
    )


def 挑價(研究: str, 今天: date) -> tuple[float | None, str]:
    """回傳（市場價或 None，說明）。"""
    合 = [q for q in 讀報價(研究) if 合格(q, 今天)]
    if not 合:
        return None, "沒有合格的同題市場價"
    價 = [q.價 for q in 合]
    if max(價) - min(價) > 分歧上限:
        return None, f"市場之間差 {100*(max(價)-min(價)):.0f} 個百分點，互相矛盾，不照抄"
    p = statistics.median(價)
    來源 = "、".join(f"{q.平台} {100*q.價:.0f}%（{q.日}）" for q in 合)
    return p, f"照抄同題市場價：{來源}"


def apply(模型機率: float, 研究: str, 今天: date) -> tuple[float, str | None]:
    """沒開就原樣回傳。開了：有合格市場價就用市場價，否則用模型機率。"""
    if not enabled():
        return 模型機率, None
    p, 說明 = 挑價(研究, 今天)
    if p is None:
        return 模型機率, f"市場優先：{說明}，使用模型機率 {100*模型機率:.0f}%。"
    p = min(max(p, 夾值[0]), 夾值[1])
    return p, f"市場優先：{說明}，交卷 {100*p:.0f}%（模型原本 {100*模型機率:.0f}%）。"
