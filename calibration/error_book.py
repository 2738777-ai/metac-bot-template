"""錯題本：從已揭曉的題目學「模型偏太滿還是太保守」，再修正下一題的機率。

法典（先寫規矩，程式照規矩跑）：
  一、只記已揭曉的是非題：題號、送出機率、結果（0/1）、送出時間、揭曉時間、眼鏡版本。沒有揭曉時間的不收。
  二、已揭曉少於 MIN_RESOLVED 題：不校正，原值輸出。
  三、校正只用「揭曉時間早於這一題送出時間」的舊題。比較及排序前一律轉為 UTC，無時區的舊資料按 UTC 解讀。
  四、校正方法：在對數勝算上畫一條線  logit(p') = a + b·logit(p)，往「不校正」(a=0, b=1) 收。
  五、套用前先自我考試：用時間較晚的三成舊題當考卷，校正後對數分數沒有明顯變好（至少 MARGIN）就不套用。
  六、校正後仍夾在 2%～98%。
  七、改了機率就要在留言最後寫一行：「錯題本校正：原 x% → y%」，留言必須反映最後送出的數字。
"""
from __future__ import annotations
import json, math
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

MIN_RESOLVED = 50
LOW, HIGH = 0.02, 0.98
SHRINK = 2.0          # 往 a=0、b=1 拉回的力道（題目少時避免亂修）
HOLDOUT = 0.3
MARGIN = 0.003        # 自我考試要贏這麼多才算真的變好，避免被運氣騙


def _logit(p: float) -> float:
    p = min(1 - 1e-6, max(1e-6, p)); return math.log(p / (1 - p))


def _sig(x: float) -> float:
    return 1 / (1 + math.exp(-x))


def _clamp(p: float) -> float:
    return min(HIGH, max(LOW, p))


def _parse_utc(value: str | None) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        timestamp = datetime.fromisoformat(value)
        if timestamp.tzinfo is None:
            return timestamp.replace(tzinfo=timezone.utc)
        return timestamp.astimezone(timezone.utc)
    except (ValueError, OverflowError):
        return None


@dataclass(frozen=True)
class Entry:
    qid: str
    p: float
    outcome: int
    submitted_at: str
    resolved_at: str
    version: str = ""


def load(path: str | Path) -> list[Entry]:
    path = Path(path)
    if not path.exists():
        return []
    out = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            r = json.loads(line)
            submitted = r.get("submitted_at")
            resolved = r.get("resolved_at")
            if (
                r.get("outcome") in (0, 1)
                and 0 <= float(r["p"]) <= 1
                and _parse_utc(submitted) is not None
                and _parse_utc(resolved) is not None
            ):
                out.append(Entry(str(r["qid"]), float(r["p"]), int(r["outcome"]), submitted, resolved, r.get("version", "")))
    return out


def fit(entries: list[Entry], iters: int = 300) -> tuple[float, float]:
    """最大概似＋往 (0,1) 收縮；牛頓法不夠穩，用簡單梯度下降，題數少也不會爆。"""
    a, b = 0.0, 1.0
    if not entries:
        return a, b
    xs = [_logit(e.p) for e in entries]; ys = [e.outcome for e in entries]; n = len(xs)
    lr = 0.5
    for _ in range(iters):
        ga = SHRINK * a / n; gb = SHRINK * (b - 1) / n
        for x, y in zip(xs, ys):
            r = _sig(a + b * x) - y
            ga += r / n; gb += r * x / n
        a -= lr * ga; b -= lr * gb
    return a, b


def log_score(ps: list[float], ys: list[int]) -> float:
    return sum(math.log(p if y else 1 - p) for p, y in zip(ps, ys)) / len(ps)


@dataclass(frozen=True)
class Decision:
    p_in: float
    p_out: float
    applied: bool
    reason: str

    def comment_line(self) -> str:      # 法典七
        return f"錯題本校正：原 {self.p_in:.0%} → {self.p_out:.0%}" if self.applied else ""


def calibrate(p: float, history: list[Entry], now: str) -> Decision:
    cutoff = _parse_utc(now)
    if cutoff is None:
        raise ValueError("Forecast time must be a valid ISO 8601 date or timestamp")

    known = []
    for entry in history:
        resolved = _parse_utc(entry.resolved_at)
        submitted = _parse_utc(entry.submitted_at)
        if submitted is not None and resolved is not None and resolved < cutoff:
            known.append((submitted, entry))
    known.sort(key=lambda pair: pair[0])
    past = [entry for _, entry in known]

    p = _clamp(p)
    if len(past) < MIN_RESOLVED:                                                               # 法典二
        return Decision(p, p, False, f"已揭曉 {len(past)} 題，未滿 {MIN_RESOLVED} 題，不校正")
    cut = int(len(past) * (1 - HOLDOUT))
    train, exam = past[:cut], past[cut:]
    a, b = fit(train)
    before = log_score([_clamp(e.p) for e in exam], [e.outcome for e in exam])
    after = log_score([_clamp(_sig(a + b * _logit(e.p))) for e in exam], [e.outcome for e in exam])
    if after <= before + MARGIN:                                                                # 法典五
        return Decision(p, p, False, f"自我考試沒變好（{before:.4f}→{after:.4f}），不校正")
    a, b = fit(past)
    q = _clamp(_sig(a + b * _logit(p)))                                                         # 法典六
    return Decision(p, q, abs(q - p) >= 0.005, f"a={a:+.3f} b={b:.3f}，自我考試 {before:.4f}→{after:.4f}")
