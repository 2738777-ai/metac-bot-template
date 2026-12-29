"""換模型開關：儲存庫變數 XIAOWANG_MODEL。沒設＝照原廠（GPT-4o），一個字都不變。
設定照抄 Metaculus 官方 run_bots.py：METAC_GPT_5_1_HIGH、METAC_GLM_5_3_FLASH。
max_tokens 和 GLM 的等待秒數不是官方設定，是我們加的保險：一票最多寫這麼多字、等這麼久。
glm-5.3 已拿掉：2026-12-29 試跑一題扣 0.38 美元，而且五票有一票被字數上限切斷。
"""
import logging
import os

from forecasting_tools import GeneralLlm

logger = logging.getLogger(__name__)

FACTORY_VOTES = 5  # 原廠每題問 5 次
SWITCHED_VOTES = 3  # 換模型時每題問 3 次：花費約少四成；官方舊題離線試算每題約少 0.5 分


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
}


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
    """每題問幾次。沒換模型（或名字打錯）＝原廠 5 次。"""
    return SWITCHED_VOTES if chosen() in PRESETS else FACTORY_VOTES
