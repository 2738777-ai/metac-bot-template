"""回本尺：分數變好，離獎金還有多遠？
官方榜 2026-12-29 讀值（ChatGPT 抄錄，賽事預定 2027-01-01 結束，會變）：
  第 16 名 919 分，顯示 53 美元，再往下沒有獎金；第 36 名 707 分（728 名有名次者的 5%）；小王 53 分，57 題。
"""
import random, statistics as st

NOW, QUESTIONS, CREDIT_LINE, PRIZE_LINE, PRIZE, ROUND_COST = 53, 57, 707, 919, 53, 5.68


def need(line, changed=QUESTIONS):
    """只改到 changed 題時，每題平均要多幾分"""
    return (line - NOW) / changed


def outlook(scores, gain, n=20000, seed=1):
    """scores：這一輪每題的實際分數；gain：每題平均多幾分。假設別人不變、題目獨立。"""
    rng = random.Random(seed)
    t = [sum(rng.choices(scores, k=len(scores))) + gain * len(scores) for _ in range(n)]
    prize = st.fmean(PRIZE * (x / PRIZE_LINE) ** 2 if x >= PRIZE_LINE else 0 for x in t)
    return dict(total=st.fmean(t), credit=sum(x >= CREDIT_LINE for x in t) / n, prize=sum(x >= PRIZE_LINE for x in t) / n, expected=prize)


def verdict(gain_vs_live, changed):
    """gain_vs_live 一定要用「新方法減正式小王」，只算同一輪小比賽的題。"""
    total = NOW + gain_vs_live * changed
    level = "進獎金圈" if total >= PRIZE_LINE else "進前 5% 附近" if total >= CREDIT_LINE else "還在陪考"
    return total, level
