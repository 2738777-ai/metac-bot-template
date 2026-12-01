"""小王預測眼鏡 v0.2 公開倉庫版
程式公開，兩段規矩文字放在 GitHub 的 Secrets，不進倉庫。
開關：儲存庫變數 XIAOWANG_LENS = 1。
規矩文字：Secrets 的 XIAOWANG_RESEARCH_RULES、XIAOWANG_FORECAST_RULES。
開關打開但沒放規矩 → 當原版跑，並印警告（寧可當原版，也不要弄壞）。
"""
import os

FINAL_MARKER = "The last thing you write"
RESEARCH_SECRET = "XIAOWANG_RESEARCH_RULES"
FORECAST_SECRET = "XIAOWANG_FORECAST_RULES"


def _rules(name: str) -> str:
    return os.getenv(name, "").strip()


def _requested() -> bool:
    return os.getenv("XIAOWANG_LENS", "").strip() == "1"


def enabled() -> bool:
    return _requested() and all(_rules(name) for name in (RESEARCH_SECRET, FORECAST_SECRET))


def warn_if_rules_missing() -> None:
    if _requested() and not enabled():
        print("[小王眼鏡] 需要兩段規矩才能開啟，本輪使用原版模式。")


def add_research(prompt: str) -> str:
    if not enabled():
        return prompt
    block = _rules(RESEARCH_SECRET)
    return prompt.rstrip() + "\n\n" + block + "\n"


def add_forecast(prompt: str) -> str:
    if not enabled():
        return prompt
    block = _rules(FORECAST_SECRET)
    i = prompt.rfind(FINAL_MARKER)
    if i == -1:
        return prompt
    return prompt[:i] + block + "\n\n" + prompt[i:]
