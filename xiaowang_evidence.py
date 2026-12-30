"""起點核對：研究說「已經發生」的事，拿來源原文對一遍。只給過去的事實，不給答案、不給機率。

開關：XIAOWANG_EVIDENCE=1。沒開時原樣返回，連檔案都不看。

第二版（ChatGPT 第 32 份）：第一版把「格式對」當成「內容真」，改一個數字、換一個網址都照樣附卡。
現在的規矩：
1 題目規格寫在程式裡（題目規格），作答時間用當下時鐘。資料夾裡的檔案不能自己改門檻或截止時間。
2 數字一律從來源原文重新讀，不收別人填好的數字。
3 原文要和另外保管的核對清單（指紋、來源、取得時間）一致。清單和原文不能放在同一個資料夾。
4 每種來源要有自己的讀法。沒有讀法的來源（例如股價）不出卡。
5 只用作答前已發布、而且那一天已經過完的報告；同一天有更正，用作答前最後發布的那份。
6 卡片只說「存檔原文寫什麼」，不說「已核實」，也不叫模型以它為準。
指紋只能證明檔案和取得時相同，不能證明取得的來源是真的；那要靠取得那一步直接連官方。
"""
import hashlib
import json
import logging
import operator
import os
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from zoneinfo import ZoneInfo

import xiaowang_climate

logger = logging.getLogger(__name__)

OPS = {"<": operator.lt, "<=": operator.le, ">": operator.gt, ">=": operator.ge}
MEANING = {
    "snow_depth": "snow depth on the ground (a level at one moment, NOT new snow)",
    "snowfall": "new snowfall that day (an amount added, NOT depth on the ground)",
}


@dataclass(frozen=True)
class Spec:
    product: str  # 例如 CLIMSP
    office: str  # 例如 KMPX
    field: str  # snow_depth 或 snowfall
    op: str
    level: str
    first: date  # 只看這一天（含）以後的報告


SPECS: dict[int, Spec] = {}  # 題號 → 規格。要人看過題目規則才加；現在是空的，所以打開也沒有卡


class Withheld(ValueError):
    pass


def enabled() -> bool:
    return os.getenv("XIAOWANG_EVIDENCE", "").strip() == "1"


def _compare(value: str, field: str, op: str, level: str) -> str:
    if value == "MM":
        return "unknown (missing)"
    limit = Decimal(level)
    if value == "T":  # 微量：大於 0、小於最小刻度，只有落在刻度外才能判斷
        smallest = Decimal(1) if field == "snow_depth" else Decimal("0.1")
        if limit >= smallest:
            return "yes" if op in ("<", "<=") else "no"
        return "unknown (trace)"
    return "yes" if OPS[op](Decimal(value), limit) else "no"


def _load(spec: Spec, folder: Path, manifest: Path, now: datetime):
    if manifest.resolve().is_relative_to(folder.resolve()):
        raise Withheld("核對清單和原文放在同一個資料夾")
    entries = json.loads(manifest.read_text(encoding="utf-8"))
    found = {}
    for path in sorted(folder.glob("*.txt")):
        raw = path.read_bytes()
        digest = hashlib.sha256(raw).hexdigest()
        entry = entries.get(digest)
        if not entry:
            raise Withheld(f"{path.name} 不在核對清單裡，內容可能被改過")
        fetched = datetime.fromisoformat(entry["retrieved"])
        if not entry["url"].startswith(("https://forecast.weather.gov/", "https://api.weather.gov/", "https://mesonet.agron.iastate.edu/", "https://www.mesonet.agron.iastate.edu/")):
            raise Withheld("來源不是氣象局或其存檔站")
        report = xiaowang_climate.parse(raw.decode("ascii", errors="replace"))
        if (report.product, report.office) != (spec.product, spec.office):
            continue
        if fetched < report.issued:
            raise Withheld("取得時間早於發布時間")
        if fetched >= now or report.partial or report.day < spec.first:
            continue
        old = found.get(report.day)
        if old and old[0].issued == report.issued and old[0] != report:
            raise Withheld("同一時間有兩份內容不同的報告")
        if not old or report.issued > old[0].issued:
            found[report.day] = (report, entry["url"], digest)
    if not found:
        raise Withheld("作答前沒有可用的報告")
    return found[max(found)]


def snapshot_card(spec: Spec, folder: Path, manifest: Path, now: datetime) -> str:
    if spec.op not in OPS or spec.field not in MEANING:
        raise Withheld("題目規格不完整")
    report, url, digest = _load(spec, folder, manifest, now)
    age = (now.astimezone(timezone.utc).date() - report.day).days
    lines = [
        "## Archived source record (past facts only, not a forecast)",
        f"- NWS Daily Climate Report {report.product} ({report.office}) for {report.day}, issued {report.issued:%Y-%m-%d %H:%M} UTC. That day was about {age} day(s) before this forecast.",
        *(f"- {MEANING[f]}: {getattr(report, f)}{'' if getattr(report, f) == 'MM' else ' inch'}." for f in MEANING),
        f"- The question uses {spec.field} {spec.op} {spec.level} inch. On {report.day} alone this was: {_compare(getattr(report, spec.field), spec.field, spec.op, spec.level)}.",
        "- T = trace, MM = missing. Other dates are not covered, and this says nothing about later dates.",
        f"- Source: {url} (sha256 {digest[:12]})",
    ]
    return "\n".join(lines)


def attach(question, research: str, now: datetime | None = None) -> str:
    """規格、清單、原文都對得上才附卡；其他情況一律原樣返回。"""
    if not enabled():
        return research
    post = getattr(question, "id_of_post", None)
    spec = SPECS.get(post) if isinstance(post, int) else None
    folder, manifest = (os.getenv(k, "").strip() for k in ("XIAOWANG_EVIDENCE_DIR", "XIAOWANG_EVIDENCE_MANIFEST"))
    if not spec or not folder or not manifest:
        return research
    try:
        text = snapshot_card(spec, Path(folder), Path(manifest), now or datetime.now(timezone.utc))
    except (OSError, ValueError, KeyError, TypeError, AttributeError, InvalidOperation) as error:
        logger.warning(f"起點核對：題號 {post} 扣住不給，原因 {error}")
        return research
    logger.info(f"起點核對：題號 {post} 附上存檔原文卡")
    return f"{research}\n\n{text}"


# ---------------------------------------------------------------- 數列格式檢查（離線工具，不會出卡）
# 紐約證交所 2026～2027 休市日與提早收盤日；其他年份或市場一律扣住。臨時休市不在表上，要另外查。
CLOSED = set(map(date.fromisoformat, """2026-01-01 2026-01-19 2026-02-16 2026-04-03 2026-05-25 2026-06-19 2026-07-03 2026-09-07 2026-11-26 2026-12-25
2027-01-01 2027-01-18 2027-02-15 2027-03-26 2027-05-31 2027-06-18 2027-07-05 2027-09-06 2027-11-25 2027-12-24""".split()))
EARLY = set(map(date.fromisoformat, "2026-11-27 2026-12-24 2027-11-26".split()))
NEW_YORK = ZoneInfo("America/New_York")
MAX_GAP_DAYS = 5
MAX_JUMP = 2


def is_session(day: date) -> bool:
    return day.year in (2026, 2027) and day.weekday() < 5 and day not in CLOSED


def close_time(day: date) -> datetime:
    return datetime(day.year, day.month, day.day, 13 if day in EARLY else 16, tzinfo=NEW_YORK)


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


def verify(spec: dict, sessions: list, rows: list) -> dict:
    """只檢查數列自己有沒有矛盾。通過不代表數字是真的，所以結果不會進提示。"""
    try:
        return _verify(spec, sessions, rows)
    except (ValueError, TypeError, InvalidOperation, KeyError, OverflowError, AttributeError):
        return _stop("invalid")


def _verify(spec, sessions, rows) -> dict:
    metric, mode, op = spec["metric"], spec["mode"], spec["op"]
    if op not in OPS or mode not in ("touch", "end") or not all(spec[k] for k in ("symbol", "unit", "session", "basis")):
        return _stop("spec")
    if metric not in ("close", "daily_value", "intraday"):
        return _stop("metric")
    if metric == "intraday" and mode != "touch":
        return _stop("intraday-end")
    level, cutoff, market = _amount(spec["level"]), _time(spec["cutoff"]), metric != "daily_value"
    if not sessions or list(sessions) != sorted(set(sessions)):
        return _stop("calendar")
    dates = [date.fromisoformat(s) for s in sessions]
    if market:
        span = (dates[0] + timedelta(days=i) for i in range((dates[-1] - dates[0]).days + 1))
        if not all(map(is_session, dates)) or dates != [d for d in span if is_session(d)]:
            return _stop("calendar")
    if [row["date"] for row in rows] != list(sessions):
        return _stop("date-list")
    column = "value" if not market else "close" if metric == "close" else "low" if op in ("<", "<=") else "high"
    values = []
    for i, (day, row) in enumerate(zip(dates, rows)):
        available = _time(row["available"])
        if row.get("final") is not True or not row.get("source"):
            return _stop("provenance")
        if available >= cutoff or (available < close_time(day) if market else available.date() <= day):
            return _stop("as-of")
        for tag in ("unit", "symbol", "session", "basis"):
            if row.get(tag) != spec[tag]:
                return _stop(tag)
        if not market and row.get("source_field") != spec["basis"]:
            return _stop("source-field")
        if "jump_explained" in row or "split_ratio" in row:
            return _stop("split")  # 有拆併股就要上游先換回題目的尺度，這裡不接受口頭說明
        if column not in row:
            return _stop("missing-field")
        value = _amount(row[column])
        if market:
            low, high, close = (_amount(row[k]) if k in row else None for k in ("low", "high", "close"))
            if low is not None and high is not None and high < low:
                return _stop("range")
            if close is not None and ((low is not None and close < low) or (high is not None and close > high)):
                return _stop("close")
            if values and (values[-1] <= 0 or value <= 0 or not Decimal(1) / MAX_JUMP < value / values[-1] < MAX_JUMP):
                return _stop("jump")
        elif i and (day - dates[i - 1]).days > MAX_GAP_DAYS:
            return _stop("gap")
        values.append(value)
    picked = range(len(values)) if mode == "touch" else [len(values) - 1]
    extreme = values[-1] if mode == "end" else min(values) if op in ("<", "<=") else max(values)
    return {
        "status": "observed", "symbol": spec["symbol"], "first": sessions[0], "last": sessions[-1], "count": len(rows),
        "field": column, "mode": mode, "op": op, "level": str(level), "value": str(extreme), "unit": spec["unit"],
        "hits": [sessions[i] for i in picked if OPS[op](values[i], level)],
    }


def card(result: dict) -> str:
    """數列檢查的文字說明，給人看，不進提示。"""
    where = f"Last observed date {result['last']} only" if result["mode"] == "end" else f"Any of {result['count']} dates {result['first']}..{result['last']}"
    return f"{result['symbol']} {result['field']}: {result['value']} {result['unit']}. {where}: {result['op']} {result['level']} -> {'yes' if result['hits'] else 'no'} (values not authenticated)"
