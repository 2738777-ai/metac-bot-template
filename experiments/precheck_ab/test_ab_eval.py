"""離線測試：用替身模型跑完整流程，不花錢、不連網。"""
import json, random, subprocess, sys, tempfile
from pathlib import Path
HERE = Path(__file__).resolve().parent


def 造題(d, n=200):
    rng = random.Random(1); qs, ans = [], []
    for i in range(n):
        old = i < 40   # 前 40 題揭曉日在模型截止日之前，應被剔除
        qs.append({"id": f"q{i}", "question_text": f"Will event {i} happen?", "resolution_criteria": "Resolves Yes if it happens.",
                   "fine_print": "", "background_info": "", "context": f"Historical rate about {rng.randint(20, 80)}%.",
                   "resolve_date": "2025-06-01" if old else "2026-11-20"})
        ans.append({"id": f"q{i}", "outcome": rng.randint(0, 1)})
    (d / "q.jsonl").write_text("".join(json.dumps(x) + "\n" for x in qs)); (d / "a.jsonl").write_text("".join(json.dumps(x) + "\n" for x in ans))


def 跑(d, *args):
    return subprocess.run([sys.executable, str(HERE / "ab_eval.py"), *args, "--dir", str(d / "out")], capture_output=True, text=True)


def test_全流程():
    d = Path(tempfile.mkdtemp()); 造題(d)
    assert "必須給 --model-cutoff" in 跑(d, "prompts", "--questions", str(d / "q.jsonl")).stderr
    r = 跑(d, "prompts", "--questions", str(d / "q.jsonl"), "--model-cutoff", "2026-06-30"); assert "留 160 題" in r.stdout, r.stderr
    pa = [json.loads(l) for l in (d / "out/prompts_A.jsonl").read_text().splitlines()]
    pb = [json.loads(l) for l in (d / "out/prompts_B.jsonl").read_text().splitlines()]
    assert all("Pre-forecast check" not in x["prompt"] for x in pa) and all("Pre-forecast check" in x["prompt"] for x in pb)
    assert all(x["prompt"].rstrip().splitlines()[-1].strip() == y["prompt"].rstrip().splitlines()[-1].strip() for x, y in zip(pa, pb))
    assert 跑(d, "run", "--fake").returncode == 0
    assert 跑(d, "seal").returncode == 0
    assert "不准重跑" in 跑(d, "run", "--fake").stderr
    out = json.loads(跑(d, "score", "--answers", str(d / "a.jsonl")).stdout)
    # 替身的 B 只是往 50% 收、答案是隨機的：必須被判成「只是變保守」，不能判通過
    assert "只是往 50% 收" in out["判定"], out["判定"]
    assert out["題數"] == 160 and "判定" in out and 0.9 < out["有效交卷率"]["A"] <= 1
    p = d / "out/preds_B.jsonl"; p.write_text(p.read_text().replace('"p": 0.', '"p": 0.0', 1))
    assert "指紋不符" in 跑(d, "score", "--answers", str(d / "a.jsonl")).stderr
    print(json.dumps(out, ensure_ascii=False))


if __name__ == "__main__":
    test_全流程(); print("全部通過")
