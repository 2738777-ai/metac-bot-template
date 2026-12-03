"""錯題本的檢查器：照法典逐條測，不連網、不叫模型。"""
import json, math, random, sys, tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
from error_book import Entry, calibrate, load, log_score, MIN_RESOLVED, LOW, HIGH


def 造(n, 太滿=1.0, seed=1, 起=0):
    """真機率 q；模型說出的是把 q 推得更極端（太滿>1）或更保守（<1）的 p。"""
    rng = random.Random(seed); out = []
    for i in range(n):
        q = rng.uniform(0.05, 0.95); y = int(rng.random() < q)
        x = math.log(q / (1 - q)) * 太滿; p = 1 / (1 + math.exp(-x))
        submitted = datetime(2026, (起+i)//28%12+1, (起+i)%28+1, i%24, tzinfo=timezone.utc)
        resolved = submitted + timedelta(hours=1)
        out.append(Entry(f"q{起+i}", p, y, submitted.isoformat(), resolved.isoformat()))
    return out


def test_法典二_題少不校正():
    d = calibrate(0.9, 造(MIN_RESOLVED - 1, 2.0), "2099-01-01")
    assert not d.applied and d.p_out == 0.9 and d.comment_line() == ""


def test_法典三_不偷看未來():
    舊 = 造(200, 2.0)
    d1 = calibrate(0.9, 舊, "2000-01-01")        # 這時間之前一題都沒有
    assert not d1.applied


def test_法典四五_太滿會被修回來_而且真的變準():
    歷史 = 造(400, 2.0, seed=2)                   # 模型太有把握
    新題 = 造(400, 2.0, seed=3, 起=10000)
    原 = [e.p for e in 新題]; 修 = [calibrate(e.p, 歷史, "2099-01-01").p_out for e in 新題]
    ys = [e.outcome for e in 新題]
    clamp = lambda p: min(HIGH, max(LOW, p))
    assert log_score(修, ys) > log_score([clamp(p) for p in 原], ys)
    assert calibrate(0.95, 歷史, "2099-01-01").p_out < 0.95


def test_法典五_本來就準就不亂改():
    歷史 = 造(400, 1.0, seed=4)
    改動 = [abs(calibrate(p, 歷史, "2099-01-01").p_out - min(HIGH, max(LOW, p))) for p in (0.1, 0.3, 0.5, 0.7, 0.9)]
    assert max(改動) < 0.05, 改動


def test_法典六_夾在範圍內():
    歷史 = 造(400, 0.4, seed=5)                   # 模型太保守 → 會被往外推
    for p in (0.01, 0.5, 0.99):
        q = calibrate(p, 歷史, "2099-01-01").p_out
        assert LOW <= q <= HIGH


def test_法典七_有改就要寫進留言():
    d = calibrate(0.95, 造(400, 2.0, seed=6), "2099-01-01")
    assert d.applied and "錯題本校正：原 95%" in d.comment_line()


def test_法典一_讀檔只收已揭曉():
    f = Path(tempfile.mkdtemp()) / "book.jsonl"
    f.write_text("\n".join(json.dumps(r) for r in [
        {"qid": "a", "p": 0.7, "outcome": 1, "submitted_at": "2026-12-01", "resolved_at": "2026-12-05"},
        {"qid": "d", "p": 0.7, "outcome": 1, "submitted_at": "2026-12-01"},
        {"qid": "b", "p": 0.7, "outcome": None, "submitted_at": "2026-12-01"},
        {"qid": "c", "p": 1.5, "outcome": 0, "submitted_at": "2026-12-01"}]), encoding="utf-8")
    assert [e.qid for e in load(f)] == ["a"]


def test_法典三_ChatGPT反例_隔天才揭曉的題不准用():
    """49 題 7/20 揭曉、第 50 題 8/2 才揭曉；在 7/25 預測時只知道 49 題 → 不准校正。"""
    書 = [Entry(str(i), 0.9, int(i % 2 == 1), f"2026-07-01T00:{i:02d}:00", "2026-07-20" if i < 49 else "2026-08-02") for i in range(50)]
    d = calibrate(0.95, 書, "2026-07-25")
    assert not d.applied and d.p_out == 0.95, d
    assert calibrate(0.95, 書, "2026-08-03").reason.startswith(("a=", "自我考試"))   # 8/3 之後 50 題都已知，才進入校正判斷


def test_法典三_不同時區按實際揭曉時間篩選():
    cutoff = "2026-08-01T00:00:00Z"
    history = [
        Entry(str(i), 0.9, i % 2, f"2026-07-01T00:{i:02d}:00", "2026-07-20")
        for i in range(49)
    ]
    for resolved_at in ("2026-07-31T23:30:00-02:00", "2026-07-31T20:00:00-04:00", "1900-99-99"):
        last = Entry("49", 0.9, 1, "2026-07-01T00:49:00", resolved_at)
        decision = calibrate(0.95, history + [last], cutoff)
        assert not decision.applied and decision.p_out == 0.95, (resolved_at, decision)
    early = Entry("49", 0.9, 1, "2026-07-01T00:49:00", "2026-08-01T07:59:59+08:00")
    assert calibrate(0.95, history + [early], cutoff).applied


if __name__ == "__main__":
    for k, v in list(globals().items()):
        if k.startswith("test_"):
            v(); print("通過", k)
