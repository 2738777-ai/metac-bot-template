"""免費對照：乙組是真的比較會判斷，還是只是把機率往五成拉？封存後才用，不花錢。
兩個對照都事先寫死，不看答案：
  膽小對照  甲組等比例往 50% 縮，縮到平均把握和乙組一樣
  限幅對照  甲組限制在 20%～80%（丙組）。乙組也限幅後再比，才看得出限幅以外的本事
"""
import math, statistics as st

LOW, HIGH = .2, .8
clip = lambda p: min(HIGH, max(LOW, p))
lp = lambda p, y: 100 * math.log(p if y else 1 - p)


def shrink(a, b):
    """縮放比例（最多 1，不放大）。只看兩組的機率。"""
    wide = st.fmean(abs(p - .5) for p in a)
    return min(1.0, st.fmean(abs(p - .5) for p in b) / wide) if wide else 1.0


def compare(rows):
    """rows: [(甲, 乙, 是否發生)]"""
    k = shrink([a for a, _, _ in rows], [b for _, b, _ in rows])
    d = {
        "乙比甲": [lp(b, y) - lp(a, y) for a, b, y in rows],
        "乙比膽小對照": [lp(b, y) - lp(.5 + k * (a - .5), y) for a, b, y in rows],
        "乙比丙": [lp(b, y) - lp(clip(a), y) for a, b, y in rows],
        "兩邊都限幅": [lp(clip(b), y) - lp(clip(a), y) for a, b, y in rows],
        "丙比甲": [lp(clip(a), y) - lp(a, y) for a, b, y in rows],
    }
    ok = lambda v, need: st.fmean(v) >= need and sum(v) - max(v) > 0
    return dict(k=k, mean={n: st.fmean(v) for n, v in d.items()}, without_best={n: sum(v) - max(v) for n, v in d.items()},
                old_gate=ok(d["乙比甲"], 5), passed=all(ok(d[n], 5) for n in ("乙比甲", "乙比膽小對照", "乙比丙", "兩邊都限幅")),
                free_clip_works=ok(d["丙比甲"], 5))
