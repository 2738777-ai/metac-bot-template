"""錢閘：只在換模型時啟用。沒換模型時完全不碰。

法典
1 每次呼叫作答模型前，先把這一次的最高可能費用扣住；扣不下就不呼叫。
2 有收據才退差額；沒收據（失敗、逾時、看不懂）就當作花了最高價。
3 讀不到帳單就不花錢。
4 開新題前要留得下整題的每一票，才去做研究，免得錢花了又交不出卷。
每日上限以世界時零點換日（台灣早上八點），帳單含這把金鑰的所有花費。
研究與解析用的小模型不經過這裡，每題另外預留 SIDE_USD。
"""
import asyncio
import math
import os

import requests

DEFAULT_DAILY_USD = 4.0
MAX_DAILY_USD = 5.0
PROMPT_TOKEN_CAP = 40_000  # 估最高價用：提示再長也算這麼多
SIDE_USD = 0.05


class BudgetStop(RuntimeError):
    """錢不夠，這次不呼叫模型。"""


def daily_limit() -> float:
    text = os.getenv("XIAOWANG_DAILY_USD", "").strip()
    if not text:
        return DEFAULT_DAILY_USD
    try:
        value = float(text)
    except ValueError:
        return 0.0  # 看不懂就不花
    return min(value, MAX_DAILY_USD) if math.isfinite(value) and value > 0 else 0.0


def key_bill() -> dict:
    reply = requests.get(
        "https://openrouter.ai/api/v1/key",
        headers={"Authorization": f"Bearer {os.environ['OPENROUTER_API_KEY']}"},
        timeout=30,
    )
    reply.raise_for_status()
    return reply.json()["data"]


def spent_today() -> float:
    return float(key_bill()["usage_daily"])


class Gate:
    def __init__(self, limit=daily_limit, read_spent=spent_today):
        self._limit, self._read, self._start, self.held, self.pledged = limit, read_spent, None, 0.0, 0.0

    def room(self) -> float:
        if self._start is None:
            try:
                start = float(self._read())
            except Exception as error:
                raise BudgetStop(f"讀不到帳單，不花錢：{type(error).__name__}") from None
            if not math.isfinite(start) or start < 0:
                raise BudgetStop("帳單數字不合理，不花錢")
            self._start = start
        return self._limit() - self._start - self.held - self.pledged

    def hold(self, usd: float) -> None:
        room = self.room()
        kept = min(self.pledged, usd)  # 先用開題時留好的錢
        if not usd > 0 or usd - kept > room + 1e-9:
            raise BudgetStop(f"今天剩 {max(room, 0):.2f} 美元可用，這次最多要 {usd:.2f}，停")
        self.pledged -= kept
        self.held += usd

    def pledge(self, usd: float) -> None:
        """開題時先把整題的票錢留好，別題不能搶。"""
        room = self.room()
        if usd > room + 1e-9:
            raise BudgetStop(f"今天剩 {max(room, 0):.2f} 美元可用，一題最多要 {usd:.2f}，這題先不做")
        self.pledged += usd

    def refund(self, held: float, actual) -> None:
        """有合理收據才退差額；實際比扣住的還多時照實補記。"""
        if isinstance(actual, (int, float)) and math.isfinite(actual) and actual > 0:
            self.held += actual - held


_gate = Gate()


def gate() -> Gate:
    return _gate


def use(new_gate: Gate) -> None:
    global _gate
    _gate = new_gate


async def ensure_question_fits(call_usd: float, votes: int) -> None:
    """開新題：整題的票錢留得下才放行，並把研究與解析的小錢記上。"""
    await asyncio.to_thread(_gate.room)  # 第一次會連網讀帳單，不要卡住別題
    _gate.pledge(call_usd * votes + SIDE_USD)
    _gate.hold(SIDE_USD)
