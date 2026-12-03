"""謀士團實驗：三家不同的模型各問一次，用公式合併；對照組是同一個模型問三次。

只用 Python 標準函式庫，不碰比賽、不送出到 Metaculus。
三個步驟（GitHub 上由 test_bot.yaml 依序呼叫）：
  plan  ：下載題目與模型清單，檢查法典，寫出 plan.json（不花錢）
  run   ：照計畫呼叫模型，超過預算就停；寫出預測並封存指紋（還不讀答案）
  score ：封存之後才讀答案，計分，寫出 report.md
"""
import argparse
import concurrent.futures as cf
import hashlib
import json
import math
import os
import random
import re
import statistics as st
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

# ══════════════════ 法典 ══════════════════
題庫網址 = "https://raw.githubusercontent.com/forecastingresearch/forecastbench-datasets/main/datasets"
市場來源 = ("manifold", "metaculus", "polymarket", "kalshi")
預設期別 = ("2026-10-11", "2026-10-25")

# 每一組：名字 → [(模型, 第幾次)]；同一個模型同一次只呼叫一次，各組共用
模型 = {
    "對照": "openai/gpt-4o-2024-11-20",
    "強": "openai/gpt-5.6-luna",
    "谷歌": "google/gemini-3.7-flash",
    "深度求索": "deepseek/deepseek-v4.1-flash",
}
組別 = {
    "對照：GPT-4o 問三次": [("對照", 0), ("對照", 1), ("對照", 2)],
    "同強：同一個強模型問三次": [("強", 0), ("強", 1), ("強", 2)],
    "謀士團：三家各問一次": [("強", 0), ("谷歌", 0), ("深度求索", 0)],
}
輸出上限 = 1500
推理模型輸出上限 = 2500   # 推理模型先想再答，1500 會被想光（DeepSeek 上次 62 次沒交卷）
連續拒絕上限 = 5        # 連續被拒絕 5 次就停（上次 403 打了 1,190 次）
溫度 = 0.3
夾值 = (0.01, 0.99)
基準率 = {"metaculus": 0.30, "manifold": 0.34, "kalshi": 0.48, "polymarket": 0.25}  # 1,222 題考前舊題

條文 = {
    "一 每組都是三票（票數相同才公平）": lambda: all(len(v) == 3 for v in 組別.values()),
    "二 謀士團的三票來自三個不同模型": lambda: len({模型[k] for k, _ in 組別["謀士團：三家各問一次"]}) == 3,
    "三 對照組和同強組各自只用一個模型": lambda: all(len({模型[k] for k, _ in 組別[g]}) == 1
                                       for g in ("對照：GPT-4o 問三次", "同強：同一個強模型問三次")),
    "四 組別裡用到的模型都有登記": lambda: all(k in 模型 for v in 組別.values() for k, _ in v),
}
# 執行時的法典（plan 階段檢查，不過就零花費結束）
#   五 每個模型上架日期早於預測日（防止模型看過答案）
#   六 每題揭曉日晚於預測日
#   七 選題只看「有沒有揭曉」，不讀答案；答案在預測封存之後才讀


def 檢查法典():
    錯 = [k for k, f in 條文.items() if not f()]
    if 錯:
        raise SystemExit("法典不過：" + "；".join(錯))


# ══════════════════ 工具 ══════════════════
def 雜湊(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def 下載(url, headers=None, timeout=60):
    req = urllib.request.Request(url, headers=headers or {})
    for 次 in range(3):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.read()
        except (urllib.error.URLError, TimeoutError):
            if 次 == 2:
                raise
            time.sleep(3)


def 寫(p: Path, obj):
    b = (json.dumps(obj, ensure_ascii=False, sort_keys=True, indent=1) + "\n").encode()
    p.write_bytes(b)
    return 雜湊(b)


L = lambda p: math.log(p / (1 - p))
S = lambda z: 1 / (1 + math.exp(-z))
夾 = lambda p: min(max(p, 夾值[0]), 夾值[1])


def 提示(q, as_of):
    bg = (q.get("background") or "").strip()
    return (
        f"Today is {as_of}. You are forecasting a question that has not resolved yet.\n\n"
        f"Question: {q['question']}\n\n"
        f"Resolution criteria: {q.get('resolution_criteria','')}\n\n"
        + (f"Background: {bg[:1500]}\n\n" if bg else "")
        + f"The question closes on {str(q.get('market_info_close_datetime',''))[:10]}.\n"
        "Think briefly (under 120 words): base rate, what is specific to this case, then adjust.\n"
        "The last line must be exactly: Probability: ZZ% (ZZ between 1 and 99)."
    )


答案格式 = re.compile(r"Probability:\s*([0-9]+(?:\.[0-9]+)?)\s*%")


def 讀機率(text):
    m = 答案格式.findall(text or "")
    if not m:
        return None
    v = float(m[-1])
    return 夾(v / 100) if 0 <= v <= 100 else None


# ══════════════════ plan ══════════════════
def plan(args):
    檢查法典()
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=False)
    清單 = json.loads(下載("https://openrouter.ai/api/v1/models"))["data"]
    目錄 = {m["id"]: m for m in 清單}
    期別 = [d.strip() for d in args.sets.split(",") if d.strip()]
    最早 = min(期別)
    價 = {}
    for k, mid in 模型.items():
        if mid not in 目錄:
            raise SystemExit(f"模型 {mid} 不在清單上。零花費結束。")
        m = 目錄[mid]
        上架 = time.strftime("%Y-%m-%d", time.gmtime(m["created"]))
        if 上架 >= 最早:   # 法典五
            raise SystemExit(f"模型 {mid} 上架 {上架}，不早於預測日 {最早}，可能看過答案。零花費結束。")
        價[k] = dict(id=mid, 上架=上架, 輸入=float(m["pricing"]["prompt"]), 輸出=float(m["pricing"]["completion"]))
    題 = []
    來源指紋 = {}
    for d in 期別:
        qb = 下載(f"{題庫網址}/question_sets/{d}-llm.json")
        rb = 下載(f"{題庫網址}/resolution_sets/{d}_resolution_set.json")
        來源指紋[d] = dict(題目=雜湊(qb), 答案=雜湊(rb))
        已揭曉 = {}
        for x in json.loads(rb)["resolutions"]:     # 法典七：只看有沒有揭曉、什麼時候，不讀 resolved_to
            if x["source"] in 市場來源 and x.get("resolved") and isinstance(x["id"], str):
                已揭曉[x["id"]] = max(已揭曉.get(x["id"], ""), x["resolution_date"] or "")
        for q in json.loads(qb)["questions"]:
            if q["source"] in 市場來源 and q["id"] in 已揭曉 and 已揭曉[q["id"]] > d:   # 法典六
                題.append(dict(key=f"{d}:{q['source']}:{q['id']}", 期=d, 來源=q["source"], id=q["id"],
                              提示=提示(q, d), 市場=q.get("freeze_datetime_value")))
    random.Random(20261203).shuffle(題)
    計畫 = dict(期別=期別, 來源指紋=來源指紋, 模型=價, 組別=組別, 題數=len(題), 題=題)
    指紋 = 寫(out / "plan.json", 計畫)
    print(f"計畫：{len(題)} 題，{len(期別)} 期；模型都早於預測日。plan.json 指紋 {指紋[:16]}")
    for k, v in 價.items():
        print(f"  {k}: {v['id']}（上架 {v['上架']}）")


# ══════════════════ run ══════════════════
def run(args):
    out = Path(args.out)
    計畫 = json.loads((out / "plan.json").read_text())
    key = os.environ.get("OPENROUTER_API_KEY", "").strip()
    if not key:
        raise SystemExit("沒有金鑰。零花費結束。")
    需要 = sorted({tuple(x) for v in 計畫["組別"].values() for x in v})   # (模型代號, 第幾次)
    上限 = float(args.max_usd)
    鎖 = threading.Lock()
    帳 = dict(已花=0.0, 預留=0.0, 停=None)

    上限詞元 = lambda k: 輸出上限 if k == "對照" else 推理模型輸出上限

    def 最壞(k, prompt):
        m = 計畫["模型"][k]
        return (len(prompt.encode()) / 2) * m["輸入"] + 上限詞元(k) * m["輸出"]

    # 開跑前先問金鑰還剩多少額度（不花錢）；不夠就把上限調低，免得半路被拒絕
    try:
        k資 = json.loads(下載("https://openrouter.ai/api/v1/key", headers={"Authorization": "Bearer " + key}))["data"]
        剩 = k資.get("limit_remaining")
        print(f"金鑰額度：上限 {k資.get('limit')}，已用 {k資.get('usage')}，剩 {剩}", flush=True)
        if 剩 is not None and float(剩) < 上限:
            上限 = max(0.0, float(剩) - 0.05)
            print(f"金鑰剩餘不夠，本次上限調成 {上限:.2f} 美元", flush=True)
    except Exception as e:  # 法典九：查不到額度就零花費結束（ChatGPT 審查指出：查詢失敗不該照原預算開跑）
        raise SystemExit(f"查不到金鑰額度（{type(e).__name__}），零花費結束。")
    帳["連續拒絕"] = 0

    def 問(k, prompt):
        m = 計畫["模型"][k]
        body = dict(model=m["id"], messages=[dict(role="user", content=prompt)], max_tokens=上限詞元(k),
                    temperature=溫度, usage=dict(include=True))
        if k != "對照":
            body["reasoning"] = dict(effort="low")
        for 次 in range(2):
            try:
                req = urllib.request.Request("https://openrouter.ai/api/v1/chat/completions",
                                             data=json.dumps(body).encode(),
                                             headers={"Authorization": "Bearer " + key,
                                                      "Content-Type": "application/json"})
                with urllib.request.urlopen(req, timeout=120) as r:
                    data = json.load(r)
                break
            except urllib.error.HTTPError as e:
                if 次 == 1 or e.code not in (429, 500, 502, 503, 504):
                    try:
                        原因 = e.read()[:300].decode("utf-8", "replace")
                    except Exception:
                        原因 = ""
                    return dict(p=None, 花=0.0, 錯=f"HTTP_{e.code}", 原因=原因)
                time.sleep(20)
            except (urllib.error.URLError, TimeoutError, ValueError):
                if 次 == 1:
                    return dict(p=None, 花=0.0, 錯="連線")
                time.sleep(10)
        msg = ((data.get("choices") or [{}])[0].get("message") or {})
        text = msg.get("content") or ""
        u = data.get("usage") or {}
        花 = u.get("cost")
        if not isinstance(花, (int, float)):
            花 = (u.get("prompt_tokens", 0) * m["輸入"] + u.get("completion_tokens", 0) * m["輸出"])
        p = 讀機率(text)
        return dict(p=p, 花=float(花), 錯=None if p is not None else "格式", 回應指紋=雜湊(text.encode()),
                    結束原因=(data.get("choices") or [{}])[0].get("finish_reason"),
                    回傳模型=data.get("model"), 輸出詞元=u.get("completion_tokens"))

    def 做一題(q):
        結果 = {}
        for k, i in 需要:
            b = 最壞(k, q["提示"])
            with 鎖:
                if 帳["停"] or 帳["已花"] + 帳["預留"] + b > 上限:
                    帳["停"] = 帳["停"] or "預算"
                    return None
                帳["預留"] += b
            r = 問(k, q["提示"])
            with 鎖:
                帳["預留"] -= b
                帳["已花"] += r["花"]
                if r["錯"] in ("HTTP_401", "HTTP_402", "HTTP_403"):
                    帳["連續拒絕"] += 1
                    if 帳["連續拒絕"] >= 連續拒絕上限:
                        帳["停"] = f"被拒絕 {r['錯']}：{r.get('原因','')[:200]}"
                else:
                    帳["連續拒絕"] = 0
            結果[f"{k}#{i}"] = r
            if 帳["停"]:
                return None
        return dict(key=q["key"], 結果=結果)

    列 = []
    with cf.ThreadPoolExecutor(max_workers=6) as ex:
        for n, r in enumerate(ex.map(做一題, 計畫["題"]), 1):
            if r:
                列.append(r)
            if n % 20 == 0:
                print(f"進度 {n}/{計畫['題數']}，完成 {len(列)} 題，已花 {帳['已花']:.4f} 美元", flush=True)
    預測 = dict(完成=len(列), 已花美元=round(帳["已花"], 6), 上限美元=上限, 停=帳["停"], 列=列)
    指紋 = 寫(out / "predictions.json", 預測)
    (out / "seal.txt").write_text(指紋 + "\n")
    print(f"封存：完成 {len(列)} 題，花 {帳['已花']:.4f} 美元，停止原因 {帳['停']}；預測指紋 {指紋[:16]}")


# ══════════════════ score ══════════════════
def 合併(ps, 法):
    ps = [p for p in ps if p is not None]
    if not ps:
        return None
    if 法 == "中位數":
        return st.median(ps)
    return 夾(S(st.mean(L(p) for p in ps)))   # 對數勝算平均


def score(args):
    out = Path(args.out)
    計畫 = json.loads((out / "plan.json").read_text())
    預測b = (out / "predictions.json").read_bytes()
    if 雜湊(預測b) != (out / "seal.txt").read_text().strip():
        raise SystemExit("預測封存指紋不符。")
    預測 = json.loads(預測b)
    答 = {}
    for d in 計畫["期別"]:                       # 法典七：封存之後才讀答案
        rb = 下載(f"{題庫網址}/resolution_sets/{d}_resolution_set.json")
        for x in json.loads(rb)["resolutions"]:
            if x["source"] in 市場來源 and x.get("resolved") and x["resolved_to"] in (0, 1, 0.0, 1.0):
                答[f"{d}:{x['source']}:{x['id']}"] = int(x["resolved_to"])
    題表 = {q["key"]: q for q in 計畫["題"]}
    方法 = {}
    for g, 票 in 計畫["組別"].items():
        方法[g + "（中位數）"] = (g, "中位數")
        方法[g + "（公式：對數平均）"] = (g, "對數")
    分 = {k: [] for k in list(方法) + ["單兵：" + k for k in 計畫["模型"]] + ["每題猜基準率", "照抄市場價（參考）"]}
    逐題 = []
    齊票數 = 0
    for row in 預測["列"]:
        k = row["key"]
        if k not in 答:
            continue
        # 法典八：主表只算每一組三票都有效的題；缺票不再補 0.5（上次補分把結果淹掉了）
        if any(row["結果"].get(f"{a}#{i}", {}).get("p") is None for v in 計畫["組別"].values() for a, i in v):
            continue
        齊票數 += 1
        y = 答[k]
        q = 題表[k]
        r = row["結果"]
        項 = {}
        for 名, (g, 法) in 方法.items():
            項[名] = 合併([r.get(f"{a}#{i}", {}).get("p") for a, i in 計畫["組別"][g]], 法)
        for m in 計畫["模型"]:
            項["單兵：" + m] = r.get(f"{m}#0", {}).get("p")
        項["每題猜基準率"] = 基準率[q["來源"]]
        try:
            項["照抄市場價（參考）"] = 夾(float(q["市場"]))
        except (TypeError, ValueError):
            項["照抄市場價（參考）"] = None
        for 名, p in 項.items():
            分[名].append(((0.5 if p is None else p) - y) ** 2)
        逐題.append(dict(key=k, 答=y, **{n: p for n, p in 項.items()}))
    n = len(逐題)
    lines = [f"# 謀士團實驗結果", "",
             f"- 完成 {預測['完成']} 題，三組都齊票、可計分 {n} 題；花費 {預測['已花美元']} 美元（上限 {預測['上限美元']}）；停止原因：{預測['停']}",
             f"- 預測封存指紋：{(out / 'seal.txt').read_text().strip()[:16]}（先封存，後讀答案）", "",
             "| 方法 | 誤差（越低越好，只算齊票題） |", "|---|---|"]
    for 名, v in sorted(分.items(), key=lambda kv: st.mean(kv[1]) if kv[1] else 9):
        if v:
            lines.append(f"| {名} | {st.mean(v):.4f} |")

    def 區間(a, b):
        d = [x - y for x, y in zip(分[a], 分[b])]
        rng = random.Random(7)
        bs = sorted(st.mean(rng.choices(d, k=len(d))) for _ in range(10000))
        return st.mean(d), bs[250], bs[9749]
    lines += ["", "## 配對比較（負數＝前者比較好）", ""]
    for a, b in [("謀士團：三家各問一次（中位數）", "對照：GPT-4o 問三次（中位數）"),
                 ("謀士團：三家各問一次（中位數）", "同強：同一個強模型問三次（中位數）"),
                 ("謀士團：三家各問一次（公式：對數平均）", "謀士團：三家各問一次（中位數）")]:
        if n:
            m, lo, hi = 區間(a, b)
            lines.append(f"- {a} 減 {b}：{m:+.4f}（95% 區間 {lo:+.4f} 到 {hi:+.4f}）")
    失敗 = {}
    for row in 預測["列"]:
        for kk, r in row["結果"].items():
            if r.get("錯"):
                失敗[kk.split("#")[0]] = 失敗.get(kk.split("#")[0], 0) + 1
    原因 = sorted({r.get("錯") + "：" + (r.get("原因") or "")[:120] for row in 預測["列"] for r in row["結果"].values() if (r.get("錯") or "").startswith("HTTP")})
    lines += ["", f"- 交卷失敗次數：{失敗 or '無'}", f"- 被拒絕原因：{原因[:5] or '無'}"]
    (out / "report.md").write_text("\n".join(lines) + "\n")
    寫(out / "scored.json", 逐題)
    print("\n".join(lines))


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("step", choices=["plan", "run", "score", "check"])
    ap.add_argument("--out", default="council-receipt")
    ap.add_argument("--sets", default=",".join(預設期別))
    ap.add_argument("--max-usd", dest="max_usd", default="3.0")
    a = ap.parse_args(argv)
    if a.step == "check":
        檢查法典()
        print(f"法典 {len(條文)} 條全過")
        return
    {"plan": plan, "run": run, "score": score}[a.step](a)


if __name__ == "__main__":
    main()
