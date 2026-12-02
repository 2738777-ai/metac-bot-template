"""小王預測眼鏡 v0.4 公開倉庫版（動態焦距）
程式公開，兩段規矩文字放在 GitHub 的 Secrets，不進倉庫。
開關：儲存庫變數 XIAOWANG_LENS = 1。
規矩文字：Secrets 的 XIAOWANG_RESEARCH_RULES、XIAOWANG_FORECAST_RULES。
開關打開但沒放規矩 → 當原版跑，並印警告（寧可當原版，也不要弄壞）。
"""
import os
import re

# ── 動態焦距法典（Grok 投影約束眼鏡 v0.4.1 的「動態焦距」，改成程式看證據來選） ──
# 一、焦距的下限由程式從研究段落算，不由模型決定：不重複的網址 ≥ MID_MIN_SOURCES → 中焦，否則遠焦。
# 二、預測規矩密鑰若含 [共同] [中焦] [遠焦] 三段標記 → 共同段＋選中那段；沒有標記 → 整段照舊（向下相容）。
# 三、研究段落＝「Your research assistant says:」到「Today is」之間；找不到就當沒有來源（遠焦）。
# 四、每題只印一行「焦距＋來源數」，規矩內容不印。
# 五、近焦由模型在共同段裡自己選：只有在找得到可查的定案紀錄時。
# 六、開關關閉時，提示跟原版一字不差。
MID_MIN_SOURCES = 3
FOCUS_TAGS = ("[共同]", "[中焦]", "[遠焦]")
RESEARCH_START = "Your research assistant says:"
RESEARCH_END = "Today is"
URL = re.compile(r"https?://[^\s)\]>\"'，。、]+")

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


def research_sources(prompt: str) -> int:
    """法典三：研究段落裡不重複的網址數。"""
    a = prompt.find(RESEARCH_START)
    if a == -1:
        return 0
    b = prompt.find(RESEARCH_END, a)
    seg = prompt[a:b if b != -1 else len(prompt)]
    return len({u.rstrip(".,;") for u in URL.findall(seg)})


def focus_for(prompt: str) -> str:
    """法典一。"""
    return "中焦" if research_sources(prompt) >= MID_MIN_SOURCES else "遠焦"


def split_focus_rules(text: str) -> dict | None:
    """法典二：三段標記都在才拆；少一段就回 None（照整段用）。"""
    if not all(tag in text for tag in FOCUS_TAGS):
        return None
    parts, cur = {}, None
    for line in text.splitlines():
        tag = line.strip()
        if tag in FOCUS_TAGS:
            cur = tag.strip("[]"); parts[cur] = []
        elif cur:
            parts[cur].append(line)
    return {k: "\n".join(v).strip() for k, v in parts.items()}


def forecast_block(prompt: str) -> str:
    text = _rules(FORECAST_SECRET)
    parts = split_focus_rules(text)
    if parts is None:
        return text
    focus = focus_for(prompt)
    print(f"[小王眼鏡] 焦距：{focus}（研究來源 {research_sources(prompt)} 條）")   # 法典四
    return (parts["共同"] + "\n" + parts[focus]).strip()


def add_forecast(prompt: str) -> str:
    if not enabled():
        return prompt
    block = forecast_block(prompt)
    i = prompt.rfind(FINAL_MARKER)
    if i == -1:
        return prompt
    return prompt[:i] + block + "\n\n" + prompt[i:]
