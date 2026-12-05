"""小王預測眼鏡 v0.2 公開倉庫版
程式公開，兩段規矩文字放在 GitHub 的 Secrets，不進倉庫。
開關：儲存庫變數 XIAOWANG_LENS = 1。
規矩文字：Secrets 的 XIAOWANG_RESEARCH_RULES、XIAOWANG_FORECAST_RULES。
開關打開但沒放規矩 → 當原版跑，並印警告（寧可當原版，也不要弄壞）。
預測前檢查：儲存庫變數 XIAOWANG_PRECHECK = 1，獨立於眼鏡。
"""
import os

FINAL_MARKER = "The last thing you write"
RESEARCH_SECRET = "XIAOWANG_RESEARCH_RULES"
FORECAST_SECRET = "XIAOWANG_FORECAST_RULES"
PRECHECK_SWITCH = "XIAOWANG_PRECHECK"

# 預測前檢查：獨立開關（XIAOWANG_PRECHECK=1），不需要眼鏡也能單獨開，方便做 A/B。
# 內容只講通用方法（參照群體、調整條件、退回基準），不含眼鏡的私密規矩。
PRECHECK_BLOCK = """Pre-forecast check. Answer these three briefly before your rationale:
(a) Reference class: name the group of past cases this question belongs to and its base rate. Say whether the rate is measured (name the data) or your judgment. If the rules, schedule, venue or data source differ from those past cases, say so and use a broader class.
(b) Adjusting conditions: name at most two conditions specific to this case that justify moving away from the base rate. For each, name the evidence and how far it moves the forecast.
(c) Fallback: a condition without evidence, or supported only by your memory of a similar past case, does not count. If no condition counts, stay at the base rate."""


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


def precheck_enabled() -> bool:
    return os.getenv(PRECHECK_SWITCH, "").strip() == "1"


def add_forecast(prompt: str) -> str:
    blocks = []
    if enabled():
        blocks.append(_rules(FORECAST_SECRET))
    if precheck_enabled():
        blocks.append(PRECHECK_BLOCK)
    if not blocks:
        return prompt
    i = prompt.rfind(FINAL_MARKER)
    if i == -1:
        return prompt
    return prompt[:i] + "\n\n".join(blocks) + "\n\n" + prompt[i:]
