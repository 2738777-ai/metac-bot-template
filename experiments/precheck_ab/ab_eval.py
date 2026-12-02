"""預測前檢查 A/B 驗收（最低成本版）

A＝原版提示，B＝原版＋預測前檢查（XIAOWANG_PRECHECK=1）。其他全部固定：
同一批題目、同一個模型版本、溫度 0、同一份背景資料（不給搜尋工具）、同一個解析規則、同一個 1%～99% 夾值。

步驟（每一步都留檔，順序不能倒）：
  1. prompts  用正式機器人的 main.py 組出兩組提示（不叫模型）
  2. run      叫模型（--fake 用替身，不花錢）
  3. seal     把兩組預測算指紋封存。封存前不准讀答案
  4. score    驗指紋，才讀答案對帳：命中數、Brier、對數分數、有效交卷率、配對信賴區間、判定

題目檔（JSONL，每行一題）：id, question_text, resolution_criteria, fine_print, background_info,
  resolve_date（YYYY-MM-DD）, context（兩組共用的背景資料，可空）
答案檔（JSONL，另外放，封存前不准打開）：id, outcome（1 或 0）
"""
import argparse, asyncio, hashlib, json, math, os, random, re, sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
FINAL = re.compile(r"(?:\*\*)?(?:Final answer\s*:\s*)?(?:\*\*)?Probability(?:\*\*)?\s*:\s*(?:\*\*\s*)?([0-9]+(?:\.[0-9]+)?)\s*%(?:\*\*)?\.?", re.I)
LOW, HIGH = 0.01, 0.99   # 兩組同一個夾值（原版範本的 1%～99%）


def 讀(p): return [json.loads(l) for l in Path(p).read_text(encoding="utf-8").splitlines() if l.strip()]
def 寫(p, rows): Path(p).write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")
def 指紋(p): return hashlib.sha256(Path(p).read_bytes()).hexdigest()


def 最後一行機率(text: str):
    lines = [l.strip() for l in text.strip().splitlines()]
    lines = [l for l in lines if l and not re.fullmatch(r"`{3,}\w*", l)]
    if not lines:
        return None
    line = re.sub(r"^(?:[-*+>]\s+|#{1,6}\s+|\d+\.\s+)", "", lines[-1].replace("：", ":")).strip("\"'`“” ")
    m = FINAL.fullmatch(line)
    if not m or float(m.group(1)) > 100:
        return None
    return min(HIGH, max(LOW, float(m.group(1)) / 100))


# ── 1. 組提示：用正式 main.py，攔下送給模型的那一刻 ──
class _攔(Exception):
    pass


def 組提示(題目們, arm, lens):
    sys.path.insert(0, str(REPO)); os.chdir(REPO)
    os.environ["XIAOWANG_PRECHECK"] = "1" if arm == "B" else "0"
    if not lens:
        os.environ.pop("XIAOWANG_LENS", None)
    from unittest.mock import patch
    import main
    from forecasting_tools import BinaryQuestion
    bot = main.FallTemplateBot2026(publish_reports_to_metaculus=False)
    out = []
    for t in 題目們:
        q = BinaryQuestion(question_text=t["question_text"], resolution_criteria=t.get("resolution_criteria", ""),
                           fine_print=t.get("fine_print", ""), background_info=t.get("background_info", ""))
        抓 = {}
        async def 假(prompt, *a, **k):
            抓["p"] = prompt; raise _攔()
        with patch.object(bot, "get_llm") as g:
            g.return_value.invoke = 假
            try:
                asyncio.run(bot._run_forecast_on_binary(q, t.get("context", "")))
            except _攔:
                pass
        out.append({"id": t["id"], "arm": arm, "prompt": 抓["p"]})
    return out


# ── 2. 叫模型 ──
def 替身(prompt):   # 不花錢的替身：有檢查就往 50% 收一點；每 25 題故意漏寫最後一行
    h = int(hashlib.sha256(prompt.split("Question:")[-1][:200].encode()).hexdigest(), 16)
    p = 15 + h % 71
    if "Pre-forecast check" in prompt:
        p = round(p * 0.8 + 50 * 0.2)
    return "rationale" if h % 25 == 0 else f"rationale\nProbability: {p}%"


def 叫模型(rows, model, fake):
    if fake:
        return [{"id": r["id"], "raw": 替身(r["prompt"])} for r in rows]
    from forecasting_tools import GeneralLlm
    llm = GeneralLlm(model=model, temperature=0, allowed_tries=4)
    async def 一題(r):
        try:
            return {"id": r["id"], "raw": await llm.invoke(r["prompt"])}
        except Exception as e:
            return {"id": r["id"], "raw": "", "error": type(e).__name__}
    async def 全部():
        sem = asyncio.Semaphore(2)   # 新帳號每分鐘請求數有限：一次最多 2 個
        async def 限(r):
            async with sem:
                return await 一題(r)
        return await asyncio.gather(*(限(r) for r in rows))
    return asyncio.run(全部())


# ── 4. 對帳 ──
def 分數(p, y):
    q = p if y == 1 else 1 - p
    return {"hit": 0.5 if p == 0.5 else float((p > 0.5) == (y == 1)), "brier": (p - y) ** 2, "log": math.log(q)}


def 重抽(diffs, n=4000, seed=7):
    rng = random.Random(seed); k = len(diffs)
    ms = sorted(sum(diffs[rng.randrange(k)] for _ in range(k)) / k for _ in range(n))
    return sum(diffs) / k, ms[int(0.025 * n)], ms[int(0.975 * n) - 1]


def 對帳(d, answers):
    seal = json.loads((d / "seal.json").read_text(encoding="utf-8"))
    for name, h in seal["files"].items():
        if 指紋(d / name) != h:
            sys.exit(f"指紋不符：{name} 在封存後被改過，這次對帳作廢")
    ans = {r["id"]: int(r["outcome"]) for r in 讀(answers)}
    pa = {r["id"]: r["p"] for r in 讀(d / "preds_A.jsonl")}
    pb = {r["id"]: r["p"] for r in 讀(d / "preds_B.jsonl")}
    ids = [i for i in pa if i in pb and i in ans]
    n = len(ids)
    有效A = sum(pa[i] is not None for i in ids) / n
    有效B = sum(pb[i] is not None for i in ids) / n
    # 無效交卷算 50%（等於這題沒拿到資訊）；另報兩組都有效的子集
    sA = [分數(pa[i] if pa[i] is not None else 0.5, ans[i]) for i in ids]
    sB = [分數(pb[i] if pb[i] is not None else 0.5, ans[i]) for i in ids]
    結果 = {"題數": n, "有效交卷率": {"A": round(有效A, 4), "B": round(有效B, 4)}}
    for k in ("hit", "brier", "log"):
        結果[k] = {"A": round(sum(x[k] for x in sA) / n, 6), "B": round(sum(x[k] for x in sB) / n, 6)}
    結果["命中數"] = {"A": sum(x["hit"] for x in sA), "B": sum(x["hit"] for x in sB)}
    # 對照組「A 只是變保守」：把 A 往 50% 收，收到跟 B 一樣保守（離 50% 的平均距離相同）
    vA = [pa[i] if pa[i] is not None else 0.5 for i in ids]; vB = [pb[i] if pb[i] is not None else 0.5 for i in ids]
    距A = sum(abs(x - 0.5) for x in vA) / n; 距B = sum(abs(x - 0.5) for x in vB) / n
    λ = min(1.0, 距B / 距A) if 距A > 0 else 1.0
    sC = [分數(0.5 + λ * (x - 0.5), ans[i]) for x, i in zip(vA, ids)]
    dc = 重抽([b["brier"] - c["brier"] for c, b in zip(sC, sB)])
    結果["保守對照收縮係數"] = round(λ, 4)
    結果["B減保守A_Brier（負＝B好）"] = [round(x, 6) for x in dc]
    db = 重抽([b["brier"] - a["brier"] for a, b in zip(sA, sB)])
    dl = 重抽([b["log"] - a["log"] for a, b in zip(sA, sB)])
    結果["B減A_Brier（負＝B好）"] = [round(x, 6) for x in db]
    結果["B減A_對數分數（正＝B好）"] = [round(x, 6) for x in dl]
    if 有效B < 有效A - 0.02:
        判 = "退回舊版：B 的有效交卷率比 A 低超過 2 個百分點"
    elif db[2] >= 0:
        判 = "不採用：B 的 Brier 沒有明確比 A 好（信賴區間跨過 0）"
    elif dl[1] <= 0:
        判 = "不採用：Brier 變好但對數分數沒有明確變好（Metaculus 用對數分數計分）"
    elif dc[2] >= 0:
        判 = "不採用：B 贏 A，但贏不過「A 單純變保守」，增益只是往 50% 收"
    else:
        判 = "候選通過：要在下一批時序封存題再複驗一次才能升級"
    結果["判定"] = 判
    return 結果


def 主(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("step", choices=["prompts", "run", "seal", "score"])
    ap.add_argument("--dir", required=True)
    ap.add_argument("--questions"); ap.add_argument("--answers")
    ap.add_argument("--model", default="openrouter/google/gemini-3.5-flash-lite")
    ap.add_argument("--model-cutoff", help="模型訓練截止日 YYYY-MM-DD：揭曉日在這之前的題目一律剔除（模型可能記得答案）")
    ap.add_argument("--fake", action="store_true"); ap.add_argument("--lens", action="store_true")
    a = ap.parse_args(argv); d = Path(a.dir); d.mkdir(parents=True, exist_ok=True)
    if a.step == "prompts":
        題 = 讀(a.questions)
        if not a.model_cutoff:
            sys.exit("必須給 --model-cutoff：歷史題可能被模型記住，先剔除揭曉日在模型截止日之前的題目")
        留 = [t for t in 題 if t["resolve_date"] > a.model_cutoff]
        print(f"題目 {len(題)} 題，剔除揭曉日不晚於 {a.model_cutoff} 的 {len(題) - len(留)} 題，留 {len(留)} 題")
        for arm in ("A", "B"):
            寫(d / f"prompts_{arm}.jsonl", 組提示(留, arm, a.lens))
    elif a.step == "run":
        if (d / "seal.json").exists():
            sys.exit("已經封存，不准重跑")
        for arm in ("A", "B"):
            rows = 叫模型(讀(d / f"prompts_{arm}.jsonl"), a.model, a.fake)
            for r in rows:
                r["p"] = 最後一行機率(r["raw"])
            寫(d / f"preds_{arm}.jsonl", rows)
        (d / "config.json").write_text(json.dumps({"model": "替身" if a.fake else a.model, "temperature": 0, "lens": a.lens}, ensure_ascii=False), encoding="utf-8")
    elif a.step == "seal":
        files = ["prompts_A.jsonl", "prompts_B.jsonl", "preds_A.jsonl", "preds_B.jsonl", "config.json"]
        seal = {"files": {f: 指紋(d / f) for f in files}}
        (d / "seal.json").write_text(json.dumps(seal, ensure_ascii=False, indent=1), encoding="utf-8")
        print("封存指紋：", hashlib.sha256(json.dumps(seal, sort_keys=True).encode()).hexdigest())
    else:
        print(json.dumps(對帳(d, a.answers), ensure_ascii=False, indent=1))


if __name__ == "__main__":
    主()
