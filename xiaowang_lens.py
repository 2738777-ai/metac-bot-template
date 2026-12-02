"""小王預測眼鏡 v0.4 公開倉庫版（動態焦距）
程式公開，兩段規矩文字放在 GitHub 的 Secrets，不進倉庫。
開關：儲存庫變數 XIAOWANG_LENS = 1。
規矩文字：Secrets 的 XIAOWANG_RESEARCH_RULES、XIAOWANG_FORECAST_RULES。
開關打開但沒放規矩 → 當原版跑，並印警告（寧可當原版，也不要弄壞）。
"""
import os
import re
from urllib.parse import urlsplit

# 只在是非題的研究文字裡數不同網址主機。主機數是焦距線索。
MID_MIN_SOURCES = 3
FOCUS_TAGS = ("[共同]", "[中焦]", "[遠焦]")
URL = re.compile(r"""https?://[^\s)\]>"'，。、；！？]+""", re.IGNORECASE)

FINAL_MARKER = "The last thing you write"
RESEARCH_SECRET = "XIAOWANG_RESEARCH_RULES"
FORECAST_SECRET = "XIAOWANG_FORECAST_RULES"


def _rules(name: str) -> str:
    return os.getenv(name, "").strip()


def _requested() -> bool:
    return os.getenv("XIAOWANG_LENS", "").strip() == "1"


def enabled() -> bool:
    if not _requested() or not _rules(RESEARCH_SECRET):
        return False
    text = _rules(FORECAST_SECRET)
    return bool(text) and (not has_focus_tags(text) or split_focus_rules(text) is not None)


def warn_if_rules_missing() -> None:
    if _requested() and not enabled():
        print("[小王眼鏡] 規矩缺少或焦距段落不完整，本輪使用原版模式。")


def dynamic_focus_enabled() -> bool:
    return enabled() and has_focus_tags(_rules(FORECAST_SECRET))


def add_research(prompt: str) -> str:
    if not enabled():
        return prompt
    block = _rules(RESEARCH_SECRET)
    return prompt.rstrip() + "\n\n" + block + "\n"


def research_sources(research: str) -> int:
    """Count distinct hosts in the research input, without opening any links."""
    hosts = set()
    for url in URL.findall(research):
        try:
            host = urlsplit(url.rstrip(".,;")).hostname
        except ValueError:
            continue
        if host and "." in host:
            hosts.add(host.rstrip(".").removeprefix("www."))
    return len(hosts)


def has_focus_tags(text: str) -> bool:
    return any(line.strip() in FOCUS_TAGS for line in text.splitlines())


def split_focus_rules(text: str) -> dict[str, str] | None:
    """Require one nonempty section per standalone tag."""
    parts: dict[str, list[str]] = {}
    current = None
    for line in text.splitlines():
        tag = line.strip()
        if tag in FOCUS_TAGS:
            current = tag
            if current in parts:
                return None
            parts[current] = []
        elif current is not None:
            parts[current].append(line)
        elif tag:
            return None
    sections = {tag: "\n".join(lines).strip() for tag, lines in parts.items()}
    if set(sections) != set(FOCUS_TAGS) or not all(sections.values()):
        return None
    return sections


def add_forecast(prompt: str, *, research: str | None = None) -> str:
    if not enabled():
        return prompt
    i = prompt.rfind(FINAL_MARKER)
    if i == -1:
        return prompt
    text = _rules(FORECAST_SECRET)
    if has_focus_tags(text):
        # Only the binary caller supplies research. Other forecast formats
        # keep their template instructions when using binary focus rules.
        if research is None:
            return prompt
        sections = split_focus_rules(text)
        if sections is None:
            return prompt
        count = research_sources(research)
        focus = "[中焦]" if count >= MID_MIN_SOURCES else "[遠焦]"
        print(f"[小王眼鏡] 預設焦距：{focus[1:-1]}（研究網址主機 {count} 個）")
        text = sections["[共同]"] + "\n" + sections[focus]
    return prompt[:i] + text + "\n\n" + prompt[i:]
