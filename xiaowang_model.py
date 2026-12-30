"""換模型開關：儲存庫變數 XIAOWANG_MODEL。沒設＝照原廠（GPT-4o），一個字都不變。
設定照抄 Metaculus 官方 run_bots.py：METAC_GPT_5_1_HIGH、METAC_GLM_5_3_FLASH。
max_tokens 和 GLM 的等待秒數不是官方設定，是我們加的保險：一票最多寫這麼多字、等這麼久。
glm-5.3 已拿掉：2026-12-29 試跑一題扣 0.38 美元，而且五票有一票被字數上限切斷。
"""
import contextlib
import contextvars
import logging
import os
import time
from datetime import datetime, timezone

from forecasting_tools import GeneralLlm, NumericQuestion

import xiaowang_agent
import xiaowang_budget

logger = logging.getLogger(__name__)

FACTORY_VOTES = 5  # 原廠每題問 5 次
# 換模型時：每題先保一票；數值題在「今天剩下的題都還保得住一票」時問兩票。
# 依據：官方 2025 年第一季舊題，十個模型的數值題第二票平均每題 +4.7 分（3.9～5.6），是非與選擇題只有 +2.2。
SWITCHED_VOTES = 1
NUMBER_VOTES = 2
DAY_QUESTIONS = 30  # 最忙的一天大約幾題（上一輪小比賽 27 題，另加主賽 3 題）
QUESTION_USD = 0.095  # 一題問一票大約花多少：研究約 0.04 加一票約 0.055（2026-12-30 試跑三票，內帳 0.2015、帳單 0.1807）
VOTE_USD = 0.055  # 多一票大約花多少


class CompleteAnswerLlm(GeneralLlm):
    """套件遇到「只有思考、沒有答案」時，會拿想到一半的草稿當答案。這裡改成算失敗並重問。"""

    def _answer_from_reasoning_content(self, message):
        logger.warning(f"{self.model} 沒寫出答案（可能想太久被切斷），這一票不算")
        return None


PRESETS = {
    "gpt-5.1-high": dict(
        model="openrouter/openai/gpt-5.1",
        timeout=900,
        allowed_tries=2,
        max_tokens=24000,
        extra_body={"reasoning": {"effort": "high"}},
    ),
    "glm-5.3-flash": dict(
        model="openrouter/z-ai/glm-5.3-flash",
        temperature=0.3,
        timeout=300,
        allowed_tries=2,
        max_tokens=24000,
        extra_body={"provider": {"order": ["z-ai/fp8"], "allow_fallbacks": False, "require_parameters": True}},
    ),
    "researcher": dict(  # 小王研究員：同一顆腦袋先自己查，再作答
        model="openrouter/google/gemini-3.8-flash",
        timeout=300,
        allowed_tries=2,
        max_tokens=24000,
        extra_body={"reasoning": {"effort": "medium"}},  # 用高強度時，一票想到快碰字數上限（2026-12-30 試跑一票 0.09 美元、一次答案不完整）
    ),
}
RESEARCHER = "researcher"
RESEARCH_USD = 0.30  # 一題的研究最多花多少；不分攤給後面的題：做得完整的幾題，比每題都只問一次值錢
RESEARCH_MIN_USD = 0.15  # 連這個都留不下，就用原本的查法
LAST_START_SECONDS = 20 * 60  # 開跑超過這麼久就不開新題：一題約 4 分鐘，整個工作 30 分鐘會被切斷
_began = time.monotonic()
STEP = dict(timeout=90, allowed_tries=1, max_tokens=8000, extra_body={"reasoning": {"effort": "medium"}})


PRICES = {  # 每百萬字元單位的美元：輸入、輸出（OpenRouter 標價，2026-12，寧可高估）
    "openrouter/openai/gpt-5.1": (1.375, 11.0),  # 取供應商裡較貴的一般價
    "openrouter/z-ai/glm-5.3-flash": (0.06, 0.25),
    "openrouter/google/gemini-3.8-flash": (0.75, 3.75),
}


SIDE_PRICES = {  # 研究、備援研究、解析、摘要用的小模型；同樣寧可高估
    "openrouter/google/gemini-3.5-flash-lite": (0.54, 4.5),
    "openrouter/openai/gpt-4o-mini": (0.15, 0.6),
    "openrouter/openai/gpt-4.1-mini": (0.4, 1.6),
    "openrouter/openai/gpt-4o": (2.5, 10.0),
}
SIDE_MAX_TOKENS = 8000  # 換模型時小模型一次最多寫這麼多，費用才有上界
SEARCH_USD = 0.10  # 帶網路搜尋的呼叫另外扣住；搜尋次數由供應商決定，這是估計，不是上界


def max_call_usd(model: str, prompt_tokens: int = xiaowang_budget.QUESTION_PROMPT_TOKENS) -> float:
    cap = next(p["max_tokens"] for p in PRESETS.values() if p["model"] == model)
    price_in, price_out = PRICES[model]
    return (prompt_tokens * price_in + cap * price_out) / 1e6


def chosen() -> str:
    return os.getenv("XIAOWANG_MODEL", "").strip()


def pick(factory: GeneralLlm) -> GeneralLlm:
    """回傳要用的作答模型。名字打錯時退回原廠並大聲警告，不讓小王停擺。"""
    name = chosen()
    if not name:
        return factory
    if name not in PRESETS:
        logger.warning(f"XIAOWANG_MODEL={name!r} 不在清單 {sorted(PRESETS)}，改用原廠模型")
        return factory
    return CompleteAnswerLlm(**PRESETS[name])


def votes() -> int:
    """每題至少問幾次。沒換模型（或名字打錯）＝原廠 5 次。"""
    return SWITCHED_VOTES if chosen() in PRESETS else FACTORY_VOTES


def plan_votes(question, room: float, now: datetime | None = None) -> tuple[float, int]:
    """這題要留多少錢、問幾票。先保住今天後面每題一票，有餘才讓數值題問第二票。
    後面還有幾題，看時鐘估：上一輪的題目大致平均分散在一整天（世界時）。
    不用「花了多少錢」倒推題數，因為花得越快，倒推會以為快做完了，方向相反。"""
    call = max_call_usd(PRESETS[chosen()]["model"])
    first = call * SWITCHED_VOTES + xiaowang_budget.SIDE_USD
    both = call * NUMBER_VOTES + xiaowang_budget.SIDE_USD
    if not isinstance(question, NumericQuestion):  # 整數題也是數值題的一種
        return first, SWITCHED_VOTES
    now = now or datetime.now(timezone.utc)
    later = DAY_QUESTIONS * (1 - (now.hour + now.minute / 60) / 24)  # 今天大約還會來幾題，至少當作一題
    keep = first + max(0.0, later - 1) * QUESTION_USD
    if room >= both and room - QUESTION_USD - VOTE_USD >= keep:
        return both, NUMBER_VOTES
    return first, SWITCHED_VOTES


_research_usd: contextvars.ContextVar = contextvars.ContextVar("xiaowang_research_usd", default=0.0)


def plan_research(question, room: float) -> tuple[float, tuple[int, float]]:
    """研究員：先留作答的錢，再留研究的錢。不夠就先少問一票，再不夠就不派研究員。"""
    if time.monotonic() - _began > LAST_START_SECONDS:
        raise xiaowang_budget.BudgetStop("這次執行的時間不夠了，這題先不做，下個整點再來")
    call = max_call_usd(PRESETS[RESEARCHER]["model"])
    for count in ((NUMBER_VOTES, SWITCHED_VOTES) if isinstance(question, NumericQuestion) else (SWITCHED_VOTES,)):
        base = call * count + xiaowang_budget.SIDE_USD
        if room >= base + RESEARCH_MIN_USD:
            research = min(RESEARCH_USD, room - base)
            return base + research, (count, research)
    return call + xiaowang_budget.SIDE_USD, (SWITCHED_VOTES, 0.0)


async def research(question, researcher: GeneralLlm, votes: int) -> str | None:
    """派研究員去查。沒選研究員、錢不夠、或他自己壞掉時回傳 None，由原本的查法接手。"""
    if chosen() != RESEARCHER or not _research_usd.get():
        return None
    brain = GeneralLlm(model=PRESETS[RESEARCHER]["model"], **STEP)

    async def search(query: str) -> str:
        return await researcher.invoke(
            f"Today is {datetime.now(timezone.utc):%Y-%m-%d}. Search the web and report only what the sources say: exact numbers, their dates, and the full link of each source. "
            f"Say so if sources disagree or nothing recent is found. Do not guess and do not forecast.\n\nSearch: {query}"
        )

    search.most = SEARCH_USD + (2000 * SIDE_PRICES[researcher.model][0] + SIDE_MAX_TOKENS * SIDE_PRICES[researcher.model][1]) / 1e6
    keep = max_call_usd(brain.model) * votes + xiaowang_agent.PARSER_USD
    try:
        return await xiaowang_agent.investigate(question, brain, search, _research_usd.get(), keep, _held_for)
    except Exception as error:  # noqa: BLE001  研究員壞掉不能讓這題交不出去
        logger.warning(f"研究員壞掉，改用原本的查法：{type(error).__name__}: {str(error)[:200]}")
        return None


@contextlib.asynccontextmanager
async def question_budget(question):
    """換模型時：一題一題做，錢留得下才開始，並回傳這題問幾票。沒換模型就什麼都不做，回傳 None。"""
    if chosen() not in PRESETS:
        yield None
        return
    if chosen() == RESEARCHER:
        async with xiaowang_budget.gate().question(0.0, lambda room: plan_research(question, room)) as (count, usd):
            _research_usd.set(usd)
            yield count
        return
    async with xiaowang_budget.gate().question(0.0, lambda room: plan_votes(question, room)) as count:
        yield count


def _prompt_bytes(llm: GeneralLlm, prompt) -> int:
    """提示長度的上界：一個字元單位至少佔一個位元組，另加外框 1000。"""
    return len(str(llm.model_input_to_message(prompt)).encode()) + 1000


def _held_for(llm: GeneralLlm, prompt) -> float:
    """這次呼叫最多要多少錢。不認得的模型不花錢。"""
    if llm.model in PRICES:
        return max_call_usd(llm.model, _prompt_bytes(llm, prompt))
    if llm.model not in SIDE_PRICES:
        raise xiaowang_budget.BudgetStop(f"不知道 {llm.model} 的價錢，不呼叫")
    if not llm.litellm_kwargs.get("max_tokens"):
        llm.litellm_kwargs["max_tokens"] = SIDE_MAX_TOKENS
    price_in, price_out = SIDE_PRICES[llm.model]
    search = SEARCH_USD if (llm.litellm_kwargs.get("extra_body") or {}).get("tools") else 0.0
    return (_prompt_bytes(llm, prompt) * price_in + llm.litellm_kwargs["max_tokens"] * price_out) / 1e6 + search


def _receipt(model: str, response):
    """回應裡的實際扣款，和照標價算的，取高的。小模型只認實際扣款，因為標價不含搜尋費。"""
    usage = getattr(response, "usage", None)
    found = []
    cost = getattr(usage, "cost", None)
    if isinstance(cost, (int, float)) and not isinstance(cost, bool) and cost > 0:
        found.append(float(cost))
    if model in PRICES:
        try:
            price_in, price_out = PRICES[model]
            found.append((usage.prompt_tokens * price_in + usage.completion_tokens * price_out) / 1e6)
        except (AttributeError, TypeError):
            pass
    return max(found) if found else None


_send = GeneralLlm._call_litellm


async def _guarded_send(self, prompt):
    """所有模型呼叫真正送出去的唯一出口。換模型時，每一次（含研究、解析、重問）都先過錢閘。"""
    if chosen() not in PRESETS:
        return await _send(self, prompt)
    gate = xiaowang_budget.gate()
    held = _held_for(self, prompt)
    gate.hold(held)
    response = await _send(self, prompt)
    gate.refund(held, _receipt(self.model, response))
    return response


GeneralLlm._call_litellm = _guarded_send
