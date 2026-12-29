"""數據算盤（天氣）：看未來＋看過去，不呼叫語言模型。

法典
  1. 只准用作答當下已經發布的預報：發布時間要早於作答前 9 小時（預報算完、上架需要時間）。
  2. 看過去＝往年同一天前後 7 天的發生率。看未來＝當時預報對目標日的數值。
  3. 兩者怎麼加權，只用前兩個冬天的預報和實況學，不准看今年的題目。
  4. 預報沒有本事時，權重會自己變成 0，答案退回歷史發生率。
  5. 題目檔不放答案。
"""
import math, statistics as st
from datetime import datetime, timedelta

LAG = timedelta(hours=9)
logit = lambda p: math.log(p / (1 - p))
sigmoid = lambda x: 1 / (1 + math.exp(-max(-30, min(30, x))))


def usable_run(as_of):
    """作答當下能用的最新一次 00 或 12 時預報"""
    t = datetime.fromisoformat(as_of) - LAG
    return t.replace(hour=12 if t.hour >= 12 else 0, minute=0, second=0, microsecond=0)


def base_rate(hits, n):
    """歷史發生率；加半次成功、半次失敗，避免 0% 和 100%"""
    return (hits + .5) / (n + 1)


def signal(value, past):
    """預報值在往年裡算高還是算低：取百分位再轉成標準分，不怕雨雪那種極端值"""
    rank = (sum(x < value for x in past) + .5 * sum(x == value for x in past) + .5) / (len(past) + 1)
    return st.NormalDist().inv_cdf(rank)


def fit(rows, ridge=2.0):
    """rows: [(歷史發生率, 預報訊號, 是否發生)] → 權重 b（不准為負）。用收縮避免資料少時太相信預報。"""
    b = 0.0
    for _ in range(100):
        g = -ridge * b
        h = ridge
        for p0, s, y in rows:
            p = sigmoid(logit(p0) + b * s)
            g += (y - p) * s
            h += p * (1 - p) * s * s
        new = max(0.0, b + g / h)
        if abs(new - b) < 1e-9:
            break
        b = new
    return b


def predict(p0, s, b):
    return min(.98, max(.02, sigmoid(logit(p0) + b * s)))


def any_of(ps, link=.3):
    """幾個地方至少一個發生。鄰近地區會一起下雪，所以在「完全獨立」和「完全同步」之間取折衷。"""
    free = 1 - math.prod(1 - p for p in ps)
    return (1 - link) * free + link * max(ps)
