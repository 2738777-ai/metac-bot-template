"""讀美國國家氣象局的每日氣候報告（產品代號 CLI 加三碼，例如 CLIMSP＝明尼亞波利斯機場）。不連網。

欄位對應表（程式只認原文的標籤，不收別人填好的數字）
  snow_depth       SNOWFALL 段的「SNOW DEPTH」       地上積了多深，是「存量」，原文寫整數
  snowfall         SNOWFALL 段的「YESTERDAY／TODAY」  那一天新下多少，是「增量」，原文帶一位小數
兩者的書寫格式不同，拿反會被擋下。T＝微量（量不到最小刻度），MM＝缺測，兩者不同，都不當成 0。
"""
import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone

ZONES = {"EST": -5, "EDT": -4, "CST": -6, "CDT": -5, "MST": -7, "MDT": -6, "PST": -8, "PDT": -7, "AKST": -9, "AKDT": -8, "HST": -10}
MONTHS = {m: i + 1 for i, m in enumerate("JAN FEB MAR APR MAY JUN JUL AUG SEP OCT NOV DEC".split())}
FORMATS = {"snow_depth": r"\d+", "snowfall": r"\d*\.\d"}
OBSERVED_COLUMN = 23  # 觀測值一定從這一欄之前開始；再往右是時間或歷史紀錄值


class BadBulletin(ValueError):
    pass


@dataclass(frozen=True)
class Bulletin:
    product: str
    office: str
    day: date
    issued: datetime
    partial: bool  # True＝當天還沒過完的暫報
    snowfall: str
    snow_depth: str


def _need(match, why):
    if not match:
        raise BadBulletin(why)
    return match


def _one(pattern, text, why):
    found = list(re.finditer(pattern, text, re.M | re.I))
    if len(found) != 1:
        raise BadBulletin(f"{why}：找到 {len(found)} 個")
    return found[0]


def _cell(line: str, field: str) -> str:
    token = _need(re.search(r"(?:^|\s{2,}|\.{3,}\s*)(MM|T|\d*\.?\d+)(?=\s|$)", line, re.I), f"{field} 沒有數值")
    if token.start(1) >= OBSERVED_COLUMN:
        raise BadBulletin(f"{field} 的觀測欄是空的")
    value = token[1].upper()
    if value not in ("T", "MM") and not re.fullmatch(FORMATS[field], value):
        raise BadBulletin(f"{field} 的寫法不對（{value}），可能拿錯欄位")
    return value


def parse(raw: str) -> Bulletin:
    text = raw.replace("\r", "").replace("\x01", "").replace("\x03", "")
    head = _one(r"^CDUS\d\d (\w{4}) (\d\d)(\d\d)(\d\d)\b.*\n(CLI\w{3})\s*$", text, "報頭")
    when = _one(r"^(\d{1,2}):?(\d\d) (AM|PM) (\w{3,4}) \w{3} (\w{3}) (\d{1,2}) (\d{4})\s*$", text, "發布時間")
    zone = when[4].upper()
    if zone not in ZONES or when[5].upper() not in MONTHS:
        raise BadBulletin(f"不認得的時區或月份：{zone} {when[5]}")
    local = datetime(int(when[7]), MONTHS[when[5].upper()], int(when[6]), int(when[1]) % 12 + (12 if when[3].upper() == "PM" else 0), int(when[2]), tzinfo=timezone(timedelta(hours=ZONES[zone])))
    issued = local.astimezone(timezone.utc)
    stamp = next((t for d in (-1, 0, 1) if (t := (issued + timedelta(days=d)).replace(hour=int(head[3]), minute=int(head[4]))).day == int(head[2])), None)
    if stamp is None or abs(stamp - issued) > timedelta(hours=1):
        raise BadBulletin("報頭時間和內文時間對不上")
    title = _one(r"^\s*\.\.\.\s*THE .* CLIMATE SUMMARY FOR (\w{3})\w* (\d{1,2}) (\d{4})\s*\.\.\.", text, "報告日期")
    day = date(int(title[3]), MONTHS[_need(re.fullmatch("|".join(MONTHS), title[1].upper()), "月份")[0]], int(title[2]))
    section = _one(r"^SNOWFALL\b[^\n]*\n(?:\([^\n]*\n)?((?:[ \t]+[^\n]*\n)+)", text, "降雪段")[1]
    row = _one(r"^[ \t]+(YESTERDAY|TODAY)\b([^\n]*)$", section, "當日降雪列")
    depth = _one(r"^[ \t]+SNOW DEPTH(?: \(IN\))?(?=\s)([^\n]*)$", section, "積雪列")
    partial = row[1].upper() == "TODAY"
    if (local.date() - day).days != (0 if partial else 1):
        raise BadBulletin("報告日期和 TODAY／YESTERDAY 對不上")
    pad = lambda m, g: " " * (m.start(g) - m.start()) + m[g]
    return Bulletin(head[5].upper(), head[1].upper(), day, issued, partial, _cell(pad(row, 2), "snowfall"), _cell(pad(depth, 1), "snow_depth"))


def split(raw: str) -> list[str]:
    """一個檔案若放了好幾份報告，照報頭切開。"""
    marks = [m.start() for m in re.finditer(r"^CDUS\d\d \w{4} \d{6}", raw.replace("\r", ""), re.M)]
    clean = raw.replace("\r", "")
    return [clean[a:b] for a, b in zip(marks, marks[1:] + [len(clean)])]
