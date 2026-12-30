"""錢閘：只在換模型時啟用。沒換模型時完全不碰。

兩道牆
甲（硬牆）供應商那把金鑰的每日上限。所有程式共用同一把金鑰，只有供應商看得到全部花費。
  金鑰沒設每日上限、或上限超過 5 美元，就一毛都不花。
乙（軟牆）這裡的帳本，每日 4 美元。目的是早點停，不要錢花了卻交不出卷。

法典
1 每次呼叫任何模型（研究、備援、作答、解析、重問）前，先扣住這次的費用；扣不下就不呼叫。
2 不認得標價的模型不呼叫；帶網路搜尋的另外多扣一筆搜尋費。
3 有收據才退差額，收據和自己算的取高的；沒收據就當作花掉扣住的錢。
4 每開一題前重讀帳單；讀不到、數字不合理，就不花錢；換日或帳單倒退就停，下個整點重來。
5 一題一題做，每題有自己的錢包；退款先回這題的錢包，做完把沒用到的還回去。
6 帳單沒追上收據時，明講「還沒結清」，不當作結清。
每日上限以世界時零點換日（台灣早上八點）。
"""
import asyncio
import contextlib
import contextvars
from datetime import datetime, timezone
import math
import os
import weakref

import requests

DEFAULT_DAILY_USD = 4.0
MAX_DAILY_USD = 5.0
QUESTION_PROMPT_TOKENS = 40_000  # 開題時估每票的提示長度；真正送出時照實際長度扣
SIDE_USD = 0.15  # 開題時替研究、解析等小模型留的錢


class BudgetStop(RuntimeError):
    """錢不夠或帳單不可信，這次不呼叫模型。"""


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


def _money(value) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0:
        raise BudgetStop("帳單數字不合理，不花錢")
    return float(value)


class Wallet:
    def __init__(self, left: float):
        self.left = left


_wallet: contextvars.ContextVar = contextvars.ContextVar("xiaowang_wallet", default=None)


def wallet() -> Wallet | None:
    """正在做的這一題的錢包；不在題目裡就是 None。"""
    return _wallet.get()


class Gate:
    def __init__(self, limit=daily_limit, read_bill=key_bill, run_limit: float = math.inf):
        self._limit, self._read, self._run_limit = limit, read_bill, run_limit
        self._start = None
        self._booked_at_read = 0.0
        self._day = None
        self._discontinued = False
        self._today = self._provider_left = 0.0
        self.booked = 0.0  # 這次執行：已扣住或已花的錢
        self.receipts = 0.0  # 其中有收據的部分
        self.reserved = 0.0  # 錢包裡還沒動的錢
        self._locks = weakref.WeakKeyDictionary()

    def refresh(self) -> None:
        day = datetime.now(timezone.utc).date()
        if self._day is not None and day != self._day:
            self._discontinued = True
            raise BudgetStop("已換日，暫停，待對帳")
        try:
            bill = self._read()
            today, cap, left, reset = (bill[k] for k in ("usage_daily", "limit", "limit_remaining", "limit_reset"))
        except Exception as error:
            raise BudgetStop(f"讀不到帳單，不花錢：{type(error).__name__}") from None
        if cap is None or reset != "daily" or _money(cap) > MAX_DAILY_USD:
            raise BudgetStop(f"金鑰必須在供應商那邊設每日上限，最多 {MAX_DAILY_USD:.0f} 美元，不花錢")
        today, left = _money(today), _money(left)
        if not cap or today + left > cap + 1e-6:
            raise BudgetStop("日額與已用、剩餘矛盾")
        if datetime.now(timezone.utc).date() != day or today + 1e-6 < self._today:
            self._discontinued = True
            raise BudgetStop("跨日或帳單回退，暫停核對")
        self._day = day
        self._booked_at_read = self.booked
        self._today, self._provider_left = today, left
        if self._start is None:
            self._start = self._today

    def room(self) -> float:
        """帳單可能晚到，別的程式也可能在花：兩種算法取花得多的那個。"""
        if self._start is None:
            self.refresh()
        if self._discontinued or self._day != datetime.now(timezone.utc).date():
            raise BudgetStop("跨日或帳單回退，暫停核對")
        delta = max(0.0, self.booked - self._booked_at_read)
        spent = max(self._start + self.booked, self._today + delta)
        return min(self._limit() - spent, self._run_limit - self.booked, self._provider_left - delta) - self.reserved

    def hold(self, usd: float) -> None:
        wallet = _wallet.get()
        room = self.room()
        kept = min(wallet.left, usd) if wallet else 0.0
        if not (math.isfinite(usd) and usd > 0) or usd - kept > room + 1e-9:
            raise BudgetStop(f"剩 {max(room, 0) + kept:.2f} 美元可用，這次最多要 {usd:.2f}，停")
        if wallet:
            wallet.left -= kept
            self.reserved -= kept
        self.booked += usd

    def refund(self, held: float, actual) -> None:
        if isinstance(actual, bool) or not isinstance(actual, (int, float)) or not math.isfinite(actual) or actual <= 0:
            return  # 沒有可信收據：扣住的錢當作花掉
        self.booked += actual - held
        self.receipts += actual
        wallet = _wallet.get()
        if wallet:  # 多退少補都先算在這題自己的錢包，不要動到別題的錢
            change = max(held - actual, -wallet.left)
            wallet.left += change
            self.reserved += change

    @contextlib.asynccontextmanager
    async def question(self, usd: float, plan=None):
        """一題一題排隊；整題的錢留得下才開始，做完把沒用到的還回去。
        plan（可不給）：重讀帳單後，照「還能用多少」決定這題要留多少錢；回傳（要留的錢、交給呼叫端的值）。"""
        lock = self._locks.setdefault(asyncio.get_running_loop(), asyncio.Lock())
        async with lock:
            await asyncio.to_thread(self.refresh)
            room, choice = self.room(), None
            if plan:
                usd, choice = plan(room)
            if usd > room + 1e-9:
                raise BudgetStop(f"剩 {max(room, 0):.2f} 美元可用，一題最多要 {usd:.2f}，這題先不做")
            wallet = Wallet(usd)
            self.reserved += usd
            token = _wallet.set(wallet)
            try:
                yield choice
            finally:
                _wallet.reset(token)
                self.reserved -= wallet.left
                wallet.left = 0.0

    async def settle(self, pause: float = 15.0, checks: int = 8) -> str:
        """等帳單追上收據再結束，讓下一個程式讀到新的數字。追不上就明講。"""
        if self._start is None or not self.booked:
            return "錢閘：這次沒有花錢。"
        for step in range(checks + 1):
            if step:
                await asyncio.sleep(pause)
            try:
                await asyncio.to_thread(self.refresh)
            except BudgetStop:
                if self._discontinued:
                    return f"錢閘：跨日或帳單回退，本次記帳 {self.booked:.4f} 美元，還沒結清"
                if step == checks:
                    return f"錢閘：無法取得最終帳單，本次記帳 {self.booked:.4f} 美元，還沒結清"
                continue
            if self._today - self._start >= self.receipts - 0.001:
                break
        billed = self._today - self._start
        unknown = self.booked - self.receipts
        done = billed >= self.receipts - 0.001 and unknown < 0.001
        if billed > self.booked + 0.001:
            return (f"錢閘：總帳增加 {billed:.4f}，本次預記 {self.booked:.4f}，差額無法歸因，還沒結清")
        return (f"錢閘：帳單增加 {billed:.4f}｜收據合計 {self.receipts:.4f}｜沒收據、先當作花掉 {unknown:.4f} 美元｜"
                + ("帳單已追上收據" if done else "還沒結清"))


_gate = Gate()


def gate() -> Gate:
    return _gate


def use(new_gate: Gate) -> None:
    global _gate
    _gate = new_gate
