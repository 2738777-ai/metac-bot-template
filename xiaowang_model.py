"""換模型開關：儲存庫變數 XIAOWANG_MODEL。沒設＝照原廠（GPT-4o），一個字都不變。
設定照抄 Metaculus 官方 run_bots.py：METAC_GPT_5_1_HIGH、METAC_GLM_5_3、METAC_GLM_5_3_FLASH。
max_tokens 和 GLM 的等待秒數不是官方設定，是我們加的保險：一票最多寫這麼多字、等這麼久。
"""
import logging
import os

from forecasting_tools import GeneralLlm

logger = logging.getLogger(__name__)

PRESETS = {
    "gpt-5.1-high": dict(
        model="openrouter/openai/gpt-5.1",
        timeout=900,
        allowed_tries=2,
        max_tokens=24000,
        extra_body={"reasoning": {"effort": "high"}},
    ),
    "glm-5.3": dict(
        model="openrouter/z-ai/glm-5.3",
        temperature=0.3,
        timeout=300,
        allowed_tries=2,
        max_tokens=24000,
        extra_body={"provider": {"order": ["z-ai/fp8"], "allow_fallbacks": False, "require_parameters": True}},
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
    return GeneralLlm(**PRESETS[name])
