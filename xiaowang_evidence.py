"""起點核對：把「已經發生的事」和核實過的紀錄對一遍，只給事實，不給答案、不給機率。

開關：環境變數 XIAOWANG_EVIDENCE=1。沒開時原樣返回，連檔案都不看。
由來：題號 46831，研究說股價已跌破 65，紀錄的盤中最低卻是 73.85，一題丟 284 分。
核心規則來自 ChatGPT 第 30 份的 evidence.py，這裡加上缺日、跳動與旗標。

法典：任何一條不符就扣住不給（withheld），並寫明原因，不猜。
1 標的、單位、交易時段、價格口徑逐筆相同；盤中和收盤不能互換。
2 問「曾低於」看盤中最低，問「曾高於」看盤中最高；問收盤只看收盤。
3 比較符號一定要寫明（< <= > >=），恰好等於時由符號決定。
4 只收作答前已經公布、已經定案的紀錄；日期清單要完整、不重複、照順序。
5 相鄰兩筆間隔太久、或一天變成兩倍以上或一半以下而沒有說明，就扣住。
6 「目前沒碰過」不能說成「以後不會碰」。

紀錄檔由外面準備：XIAOWANG_EVIDENCE_DIR 裡的 <題號>.json，內容是 spec、sessions、rows。這裡不連網、不花錢。
"""
import json
import logging
import operator
import os
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path

logger = logging.getLogger(__name__)

OPS = {"<": operator.lt, "<=": operator.le, ">": operator.gt, ">=": operator.ge}
METRICS = ("close", "daily_value", "intraday")
MAX_GAP_DAYS = 5
MAX_JUMP = 2


def enabled() -> bool:
    return os.getenv("XIAOWANG_EVIDENCE", "").strip() == "1"


def _amount(value) -> Decimal:
    if type(value) not in (int, float, str, Decimal):
        raise ValueError
    number = Decimal(str(value))
    if not number.is_finite():
        raise ValueError
    return number


def _time(text: str) -> datetime:
    moment = datetime.fromisoformat(text)
    if moment.tzinfo is None:
        raise ValueError
    return moment


def _stop(reason: str) -> dict:
    return {"status": "withheld", "reason": reason}


def _skipped_weekdays(days: list[date]) -> list[str]:
    known, day, skipped = set(days), days[0], []
    while day < days[-1]:
        if day.weekday() < 5 and day not in known:
            skipped.append(day.isoformat())
        day += timedelta(days=1)
    return skipped


def verify(spec: dict, sessions: list, rows: list) -> dict:
    try:
        return _verify(spec, sessions, rows)
    except (ValueError, TypeError, InvalidOperation, KeyError, OverflowError, AttributeError):
        return _stop("invalid")


def _verify(spec, sessions, rows) -> dict:
    metric, mode, op = spec["metric"], spec["mode"], spec["op"]
    if op not in OPS or mode not in ("touch", "end") or not all(spec[k] for k in ("symbol", "unit", "session", "basis")):
        return _stop("spec")
    if metric not in METRICS:
        return _stop("metric")
    if metric == "intraday" and mode != "touch":
        return _stop("intraday-end")
    level, cutoff = _amount(spec["level"]), _time(spec["cutoff"])
    if not sessions or list(sessions) != sorted(set(sessions)):
        return _stop("calendar")
    if [row["date"] for row in rows] != list(sessions):
        return _stop("date-list")
    column = "value" if metric == "daily_value" else "close" if metric == "close" else "low" if op in ("<", "<=") else "high"
    days, values = [], []
    for row in rows:
        day, available = date.fromisoformat(row["date"]), _time(row["available"])
        if day >= cutoff.date() or available >= cutoff or available.date() < day:
            return _stop("as-of")
        if row.get("final") is not True or not row.get("source"):
            return _stop("provenance")
        for tag in ("unit", "symbol", "session", "basis"):
            if row.get(tag) != spec[tag]:
                return _stop(tag)
        if column not in row:
            return _stop("missing-field")
        value = _amount(row[column])
        if metric != "daily_value":
            low, high = (_amount(row[k]) if k in row else None for k in ("low", "high"))
            close = _amount(row["close"]) if "close" in row else None
            if low is not None and high is not None and high < low:
                return _stop("range")
            if close is not None and ((low is not None and close < low) or (high is not None and close > high)):
                return _stop("close")
            if values and not row.get("jump_explained"):
                before = values[-1]
                if before <= 0 or value <= 0 or not Decimal(1) / MAX_JUMP < value / before < MAX_JUMP:
                    return _stop("jump")
        if days and (day - days[-1]).days > int(spec.get("max_gap_days", MAX_GAP_DAYS)):
            return _stop("gap")
        days.append(day)
        values.append(value)
    picked = range(len(values)) if mode == "touch" else [len(values) - 1]
    extreme = values[-1] if mode == "end" else min(values) if op in ("<", "<=") else max(values)
    skipped = _skipped_weekdays(days)
    return {
        "status": "observed",
        "symbol": spec["symbol"],
        "first": sessions[0],
        "last": sessions[-1],
        "count": len(rows),
        "field": column,
        "basis": spec["basis"],
        "mode": mode,
        "op": op,
        "level": str(level),
        "value": str(extreme),
        "unit": spec["unit"],
        "hits": [sessions[i] for i in picked if OPS[op](values[i], level)],
        "skipped_weekdays": skipped,
        "sources": sorted({row["source"] for row in rows}),
    }


def card(result: dict) -> str:
    """給作答模型看的事實卡（英文，因為整份提示是英文）。"""
    name = {"low": "intraday low", "high": "intraday high", "close": "close", "value": "daily value"}[result["field"]]
    kind = "Last value" if result["mode"] == "end" else "Lowest" if result["op"] in ("<", "<=") else "Highest"
    hits = ", ".join(result["hits"]) or "none"
    lines = [
        "## Verified record (past facts only, not a forecast)",
        f"- Series: {result['symbol']} {name}, {result['basis']}, {result['count']} completed observations from {result['first']} to {result['last']}.",
        f"- {kind}: {result['value']} {result['unit']}.",
        f"- Dates in this record with {name} {result['op']} {result['level']} {result['unit']}: {hits}.",
        "- This covers only the dates above. It says nothing about later dates.",
        "- If the research above disagrees about these dates, the record is what was checked against the source.",
    ]
    if result["skipped_weekdays"]:
        lines.append(f"- Weekdays without an observation: {', '.join(result['skipped_weekdays'])}.")
    lines.append(f"- Source: {'; '.join(result['sources'])}")
    return "\n".join(lines)


def attach(question, research: str) -> str:
    """有核實過的紀錄才附卡；沒開、沒檔案、核不過，都原樣返回。"""
    if not enabled():
        return research
    folder, post = os.getenv("XIAOWANG_EVIDENCE_DIR", "").strip(), getattr(question, "id_of_post", None)
    if not folder or not isinstance(post, int):
        return research
    try:
        pack = json.loads((Path(folder) / f"{post}.json").read_text(encoding="utf-8"))
        result = verify(pack["spec"], pack["sessions"], pack["rows"])
    except FileNotFoundError:
        return research
    except (OSError, ValueError, KeyError, TypeError):
        result = _stop("unreadable")
    if result["status"] != "observed":
        logger.warning(f"起點核對：題號 {post} 扣住不給，原因 {result['reason']}")
        return research
    logger.info(f"起點核對：題號 {post} 附上紀錄卡")
    return f"{research}\n\n{card(result)}"
