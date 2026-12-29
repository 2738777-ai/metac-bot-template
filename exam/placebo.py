"""膽小對照：乙組是真的比較會判斷，還是只是把機率往五成縮？封存後才用，不花錢。
做法：把甲組的機率等比例往 50% 縮，縮到平均把握和乙組一樣（這一步不看答案），再拿乙組和它比。
用法：python3 placebo.py responses.jsonl 封存指紋 key.json
"""
import hashlib, json, math, statistics as st, sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE / "teacher"), str(HERE / "runner")]


def shrink(a, b):
    """回傳縮放比例（最多 1，不放大）。只看兩組的機率，不看答案。"""
    wide = st.fmean(abs(p - .5) for p in a)
    return min(1.0, st.fmean(abs(p - .5) for p in b) / wide) if wide else 1.0


def compare(rows):
    """rows: [(甲, 乙, 是否發生)]"""
    k = shrink([a for a, _, _ in rows], [b for _, b, _ in rows])
    lp = lambda p, y: 100 * math.log(p if y else 1 - p)
    plain = [lp(b, y) - lp(a, y) for a, b, y in rows]
    fair = [lp(b, y) - lp(.5 + k * (a - .5), y) for a, b, y in rows]
    ok = lambda d, need: st.fmean(d) >= need and sum(d) - max(d) > 0
    return dict(k=k, plain=st.fmean(plain), fair=st.fmean(fair), fair_without_best=sum(fair) - max(fair),
                old_gate=ok(plain, 5), passed=ok(plain, 5) and ok(fair, 5))


if __name__ == "__main__":
    import score
    data = Path(sys.argv[1]).read_bytes()
    if hashlib.sha256(data).hexdigest() != sys.argv[2]:
        raise SystemExit("封存指紋不符")
    out, _ = score.assess(score.parse(data), sys.argv[3])
    key = json.loads(Path(sys.argv[3]).read_text())
    r = compare([(x["a"], x["b"], key[x["id"]]["y"]) for x in out])
    print(f"甲組保留 {r['k']:.0%} 的把握後，乙組每題仍多 {r['fair']:+.2f} 分，拿掉最好一題合計 {r['fair_without_best']:+.1f}")
    print("原過關線：", "過" if r["old_gate"] else "沒過", "｜加上膽小對照：", "過" if r["passed"] else "沒過")
