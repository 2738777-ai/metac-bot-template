"""預測前檢查 A/B 驗收（最低成本版）

A＝原版提示，B＝原版＋預測前檢查（XIAOWANG_PRECHECK=1）。
若指定 --premise-guard，兩組均開短提示，僅 B 加前提穩定性規則。

步驟（每一步都留檔，順序不能倒）：
  1. prompts  用正式機器人的 main.py 組出兩組提示（不叫模型）
  2. run      叫模型（--fake 用替身，不花錢）
  3. seal     把兩組預測算指紋封存。封存前不准讀答案
  4. score    驗指紋，才讀答案對帳：命中數、Brier、對數分數、有效交卷率、配對信賴區間、判定

題目和答案的 JSONL 格式見 README.md。
"""
import argparse, asyncio, hashlib, json, math, os, random, re, sys
from datetime import date, datetime
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
FINAL = re.compile(r"(?:\*\*)?(?:Final answer\s*:\s*)?(?:\*\*)?Probability(?:\*\*)?\s*:\s*(?:\*\*\s*)?([0-9]+(?:\.[0-9]+)?)\s*%(?:\*\*)?\.?", re.I)
LOW, HIGH = 0.01, 0.99   # 兩組同一個夾值（原版範本的 1%～99%）
SEALED_FILES = ("cohort.json", "prompts_A.jsonl", "prompts_B.jsonl",
                "preds_A.jsonl", "preds_B.jsonl", "config.json")
PREMISE_GUARD = (
    "Premise stability: if the supplied pre-forecast evidence documents a change "
    "in a premise needed by a historical adjustment, name the source and drop "
    "that adjustment. Fall back to the applicable base rate if no supported "
    "adjustments remain. Treat model recollection, analogies and duplicate "
    "reports of one source as insufficient evidence."
)


def 讀(p): return [json.loads(l) for l in Path(p).read_text(encoding="utf-8").splitlines() if l.strip()]
def 寫(p, rows): Path(p).write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")
def 指紋(p): return hashlib.sha256(Path(p).read_bytes()).hexdigest()


def iso_date(value):
    parsed = date.fromisoformat(value)
    if parsed.isoformat() != value:
        raise ValueError(f"日期必須是 YYYY-MM-DD：{value}")
    return parsed


def keyed(rows, source):
    by_id = {}
    for row in rows:
        key = row["id"]
        if not isinstance(key, str) or not key.strip() or key in by_id:
            raise ValueError(f"{source} 的題號無效或重複：{key!r}")
        by_id[key] = row
    return by_id


def load_cohort(d):
    return json.loads((d / "cohort.json").read_text(encoding="utf-8"))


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


def 組提示(題目們, arm, lens, premise_guard):
    sys.path.insert(0, str(REPO))
    os.environ["XIAOWANG_PRECHECK"] = "1" if arm == "B" or premise_guard else "0"
    os.environ["XIAOWANG_LENS"] = "1" if lens else "0"
    from unittest.mock import patch
    import main
    import xiaowang_lens
    from forecasting_tools import BinaryQuestion
    if lens and not xiaowang_lens.enabled():
        raise ValueError("--lens 需要既有的兩段眼鏡規則")
    bot = main.FallTemplateBot2026(publish_reports_to_metaculus=False)
    out = []
    for t in 題目們:
        q = BinaryQuestion(question_text=t["question_text"], resolution_criteria=t.get("resolution_criteria", ""),
                           fine_print=t.get("fine_print", ""), background_info=t.get("background_info", ""))
        as_of = iso_date(t["as_of"])

        class ForecastClock(datetime):
            @classmethod
            def now(cls, tz=None):
                return cls(as_of.year, as_of.month, as_of.day, tzinfo=tz)

        抓 = {}
        async def 假(prompt, *a, **k):
            抓["p"] = prompt; raise _攔()
        with patch.object(bot, "get_llm") as g, patch.object(main, "datetime", ForecastClock):
            g.return_value.invoke = 假
            try:
                asyncio.run(bot._run_forecast_on_binary(q, t.get("context", "")))
            except _攔:
                pass
        prompt = 抓["p"]
        if premise_guard and arm == "B":
            prefix, marker, ending = prompt.rpartition(xiaowang_lens.FINAL_MARKER)
            if not marker:
                raise ValueError("找不到正式提示的機率格式指令")
            prompt = prefix + PREMISE_GUARD + "\n\n" + marker + ending
        out.append({"id": t["id"], "arm": arm, "prompt": prompt})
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
    llm = GeneralLlm(model=model, temperature=0, allowed_tries=1)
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
    if set(seal["files"]) != set(SEALED_FILES):
        raise ValueError("封存檔案清單不完整")
    for name, h in seal["files"].items():
        if 指紋(d / name) != h:
            sys.exit(f"指紋不符：{name} 在封存後被改過，這次對帳作廢")
    cohort = load_cohort(d)
    questions = keyed(cohort["questions"], "封存題目")
    ids = list(questions)
    cutoff = iso_date(cohort["model_cutoff"])
    answer_rows = keyed(讀(answers), "答案")
    missing = questions.keys() - answer_rows.keys()
    if missing:
        raise ValueError(f"缺少 {len(missing)} 題答案，待完整對帳")
    ans = {}
    for i, question in questions.items():
        row = answer_rows[i]
        if type(row["outcome"]) is not int or row["outcome"] not in (0, 1):
            raise ValueError(f"{i} 的答案必須是整數 0 或 1")
        if iso_date(row["outcome_known_date"]) <= max(cutoff, iso_date(question["as_of"])):
            raise ValueError(f"{i} 的結果在模型截止日或預測日當日以前已可知，整批不予判定")
        ans[i] = row["outcome"]
    pa, pb = [prediction_map(d, arm, questions) for arm in ("A", "B")]
    n = len(ids)
    count_a = sum(pa[i] is not None for i in ids)
    count_b = sum(pb[i] is not None for i in ids)
    # 無效交卷在分數中按 50% 計，另計有效交卷率。
    sA = [分數(pa[i] if pa[i] is not None else 0.5, ans[i]) for i in ids]
    sB = [分數(pb[i] if pb[i] is not None else 0.5, ans[i]) for i in ids]
    結果 = {
        "比較": "前提穩定性" if cohort["premise_guard"] else "預測前檢查",
        "題數": n,
        "有效交卷率": {"A": round(count_a / n, 4), "B": round(count_b / n, 4)},
    }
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
    changed_brier = None
    if cohort["premise_guard"]:
        changed = [index for index, i in enumerate(ids) if questions[i].get("premise_change_source")]
        結果["已標記前提改變"] = {
            "題數": len(changed),
            "命中數": {arm: sum(scores[j]["hit"] for j in changed)
                       for arm, scores in (("A", sA), ("B", sB))},
        }
        if len(changed) >= 2:
            changed_brier = 重抽([sB[j]["brier"] - sA[j]["brier"] for j in changed])
            結果["已標記前提改變"]["B減A_Brier"] = [round(x, 6) for x in changed_brier]
    if 50 * (count_a - count_b) > n:
        判 = "退回舊版：B 的有效交卷率比 A 低超過 2 個百分點"
    elif db[2] >= 0:
        判 = "不採用：B 的 Brier 沒有明確比 A 好（信賴區間跨過 0）"
    elif dl[1] <= 0:
        判 = "不採用：Brier 變好但對數分數沒有明確變好（Metaculus 用對數分數計分）"
    elif dc[2] >= 0:
        判 = "不採用：B 未明確贏過「A 只是往 50% 收」的保守對照"
    elif cohort["premise_guard"] and (changed_brier is None or changed_brier[2] >= 0):
        判 = "不採用：已標記前提改變的題目不足，或其 Brier 改善不明確"
    else:
        判 = "候選通過：要在下一批時序封存題再複驗一次才能升級"
    結果["判定"] = 判
    return 結果


def prediction_map(d, arm, questions):
    rows = keyed(讀(d / f"preds_{arm}.jsonl"), f"{arm} 組預測")
    if rows.keys() != questions.keys():
        raise ValueError(f"{arm} 組預測題號與封存題目不一致")
    return {i: row["p"] for i, row in rows.items()}


def 主(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("step", choices=["prompts", "run", "seal", "score"])
    ap.add_argument("--dir", required=True)
    ap.add_argument("--questions"); ap.add_argument("--answers")
    ap.add_argument("--model", help="真模型執行時必填。使用供應商可固定的版本")
    ap.add_argument("--model-cutoff", help="模型訓練截止日 YYYY-MM-DD：揭曉日在這之前的題目一律剔除（模型可能記得答案）")
    ap.add_argument("--fake", action="store_true"); ap.add_argument("--lens", action="store_true")
    ap.add_argument("--premise-guard", action="store_true",
                    help="組提示時讓 A/B 都開短提示，只在 B 加前提穩定性規則")
    a = ap.parse_args(argv); d = Path(a.dir); d.mkdir(parents=True, exist_ok=True)
    if a.step in ("prompts", "run", "seal") and (d / "seal.json").exists():
        sys.exit("已經封存，不准重跑或重封存")
    if a.step == "prompts":
        if not a.model_cutoff or not a.questions:
            sys.exit("必須給 --model-cutoff 和 --questions")
        if (d / "run.started").exists():
            sys.exit("本批已執行，請用新目錄組提示")
        cutoff = iso_date(a.model_cutoff)
        題 = list(keyed(讀(a.questions), "題目").values())
        留 = []
        for t in 題:
            as_of = iso_date(t["as_of"])
            target = iso_date(t["resolve_date"])
            if target <= as_of:
                raise ValueError(f"{t['id']} 的預測日必須早於預計揭曉日")
            if "outcome" in t or "outcome_known_date" in t:
                raise ValueError(f"{t['id']} 的答案欄位必須另外保存")
            if target > cutoff:
                留.append(t)
        print(f"題目 {len(題)} 題，剔除揭曉日不晚於 {a.model_cutoff} 的 {len(題) - len(留)} 題，留 {len(留)} 題")
        if len(留) < 2:
            sys.exit("符合時間條件的題目少於 2 題")
        for arm in ("A", "B"):
            寫(d / f"prompts_{arm}.jsonl", 組提示(留, arm, a.lens, a.premise_guard))
        cohort = {
            "model_cutoff": a.model_cutoff,
            "lens": a.lens,
            "premise_guard": a.premise_guard,
            "questions": [{k: t[k] for k in ("id", "as_of", "premise_change_source") if k in t} for t in 留],
        }
        (d / "cohort.json").write_text(json.dumps(cohort, ensure_ascii=False), encoding="utf-8")
    elif a.step == "run":
        if not a.fake and not a.model:
            sys.exit("真模型必須給 --model")
        cohort = load_cohort(d)
        questions = keyed(cohort["questions"], "題目")
        prompt_sets = {}
        for arm in ("A", "B"):
            prompts = keyed(讀(d / f"prompts_{arm}.jsonl"), f"{arm} 組提示")
            if prompts.keys() != questions.keys() or any(row["arm"] != arm for row in prompts.values()):
                raise ValueError(f"{arm} 組提示與原題目或組別不一致")
            prompt_sets[arm] = list(prompts.values())
        try:
            (d / "run.started").touch(exist_ok=False)
        except FileExistsError:
            sys.exit("本批已啟動過，請保留紀錄並使用新目錄")
        for arm in ("A", "B"):
            rows = 叫模型(prompt_sets[arm], a.model, a.fake)
            for r in rows:
                r["p"] = 最後一行機率(r["raw"])
                if cohort["lens"] and r["p"] is not None:
                    r["p"] = min(0.98, max(0.02, r["p"]))
            寫(d / f"preds_{arm}.jsonl", rows)
        (d / "config.json").write_text(json.dumps({"model": "替身" if a.fake else a.model, "temperature": 0, "lens": cohort["lens"]}, ensure_ascii=False), encoding="utf-8")
    elif a.step == "seal":
        questions = keyed(load_cohort(d)["questions"], "題目")
        for arm in ("A", "B"):
            prediction_map(d, arm, questions)
        seal = {"files": {f: 指紋(d / f) for f in SEALED_FILES}}
        with (d / "seal.json").open("x", encoding="utf-8") as handle:
            json.dump(seal, handle, ensure_ascii=False, indent=1)
        print("封存指紋：", hashlib.sha256(json.dumps(seal, sort_keys=True).encode()).hexdigest())
    else:
        if not a.answers:
            sys.exit("對帳必須給 --answers")
        print(json.dumps(對帳(d, a.answers), ensure_ascii=False, indent=1))


if __name__ == "__main__":
    try:
        主()
    except (KeyError, TypeError, ValueError, OSError) as exc:
        sys.exit(str(exc))
