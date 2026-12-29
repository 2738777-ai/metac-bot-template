"""老師端唯一入口。先驗整包封存，再計分；任何一項對不上就不計分。
用法：python3 grade.py 封存資料夾 SHA256SUMS的指紋 key.json
"""
import hashlib, json, sys
from decimal import Decimal as D
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE / "teacher"), str(HERE / "runner")]
import score
from candidate import verified
from execute import MODEL_OK, PRICE_CAP, SETTINGS, SETTINGS_ID, upper
from payback import need, verdict, CREDIT_LINE, PRIZE_LINE
from pilot import parse
from placebo import compare


def audit(folder, seal):
    """回傳收據。錯一項就丟 ValueError。"""
    f = Path(folder)
    sums = (f / "SHA256SUMS").read_bytes()

    def must(ok, why):
        if not ok:
            raise ValueError("不計分：" + why)
    must(hashlib.sha256(sums).hexdigest() == seal, "整包指紋不符")
    listed = dict(reversed(l.split("  ", 1)) for l in sums.decode().splitlines())
    must(set(listed) == {"responses.jsonl", "reverse_checks.jsonl", "settings.json", "ledger.jsonl"}, "不是考完的真考卷")
    for name, h in listed.items():
        must(hashlib.sha256((f / name).read_bytes()).hexdigest() == h, f"{name} 被改過")
    s = json.loads((f / "settings.json").read_text(encoding="utf8"))
    rows, ledger = parse((f / "responses.jsonl").read_bytes()), parse((f / "ledger.jsonl").read_bytes())
    must(s["real"] is True, "這是假考")
    must(s["stopped"] is None, f"執行器停考：{s['stopped']}")
    must(s["settings"] == SETTINGS and s["settings_id"] == SETTINGS_ID, "設定不同")
    papers = verified()
    must([r["ticket_sha"] for r in rows] == [q["ticket_sha"] for q in papers], "考卷不齊或順序不對")
    must(len({r["served_model"] for r in rows}) == 1 and MODEL_OK.fullmatch(str(rows[0]["served_model"])), "實際模型版本不一致")
    must({str(r["provider"]).lower() for r in rows} == {"openai"}, "實際供應商不對")
    must(all(r["generation"] for r in rows) and len({r["generation"] for r in rows}) == len(rows), "收據編號缺少或重複")
    # 從流水帳重新算一次，不相信總結
    reserved, paid, closed = {}, {}, {}
    for e in ledger:
        if e["event"] == "預留":
            must(e["send"] not in reserved, "同一次發送預留兩次")
            reserved[e["send"]] = D(e["usd"])
        elif e["event"] in ("收據", "沒收據"):
            must(e["send"] in reserved and e["send"] not in closed, "結帳對不到發送")
            closed[e["send"]] = e["event"]
            if e["event"] == "收據":
                paid[e["send"]] = D(e["usd"])
    must(set(closed) == set(reserved), "有發送沒有結局")
    must(paid == {r["send"]: D(r["usd"]) for r in rows}, "收據和流水帳不同")
    unsettled = sum((v for k, v in reserved.items() if closed[k] == "沒收據"), D(0))
    must(D(s["paid_usd"]) == sum(paid.values()) and D(s["unsettled_usd"]) == unsettled and s["sends"] == len(reserved), "總結和流水帳不同")
    must(sum(paid.values()) + unsettled <= D(s["approved_usd"]) <= 1, "超過核准額")
    must(all(D(r["usd"]) <= upper(q["prompt"], PRICE_CAP) for r, q in zip(rows, papers)), "有一份實扣超過上限")
    return rows, dict(paid=sum(paid.values()), unsettled=unsettled)


def main(folder, seal, key_path):
    rows, money = audit(folder, seal)
    print(f"封存包通過。已付 {money['paid']} 美元；沒有收據、當成已扣的 {money['unsettled']} 美元" + ("（請對供應商帳單）" if money["unsettled"] else ""))
    out, _ = score.assess(rows, key_path)
    key = json.loads(Path(key_path).read_text())
    for title, pick in (("全部", out), ("只看小比賽", [x for x in out if x["group"].startswith("minibench")])):
        r = compare([(x["a"], x["b"], key[x["id"]]["y"]) for x in pick])
        print(f"\n【{title}】{len(pick)} 題")
        for n, v in r["mean"].items():
            print(f"  {n}：每題 {v:+.2f}，拿掉最好一題合計 {r['without_best'][n]:+.1f}")
        print("  方法初選：", "過" if r["passed"] else "沒過", "｜免費限幅本身就有用：", "是" if r["free_clip_works"] else "否")
    mini = [x for x in out if x["group"].startswith("minibench")]
    print("\n【回本尺】只用小比賽、和正式小王比")
    for name, field in (("甲組（只換模型）", "a_vs_old"), ("乙組（換模型＋五步）", "vs_old")):
        gain = sum(x[field] for x in mini) / len(mini)
        total, level = verdict(gain, len(mini))
        print(f"  {name}：每題 {gain:+.2f} → 推估總分 {total:.0f}（{level}）")
    print(f"  只改這 {len(mini)} 題，到 {CREDIT_LINE} 分每題要 +{need(CREDIT_LINE, len(mini)):.1f}，到 {PRIZE_LINE} 分要 +{need(PRIZE_LINE, len(mini)):.1f}")
    print("  這是算術情境，不是實績；要用新題複考。")


if __name__ == "__main__":
    main(*sys.argv[1:4])
