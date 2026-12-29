"""只看不交卷：用指定模型回答幾題，量每題真正花多少錢。
用法：XIAOWANG_MODEL=gpt-5.1-high python xiaowang_trial.py --posts 47049,47050 --max-usd 2
保險：不發布、交卷的函式換成會報錯的、任何送往 Metaculus 的資料一律擋、花費碰到上限就停。
"""
import argparse
import asyncio
import os

import requests
from forecasting_tools import MetaculusClient, MonetaryCostManager

import xiaowang_budget
import xiaowang_model

READ_ONLY = {"_post_json_to_questions_while_handling_groups"}  # 只是把讀回來的題目拆開，不連網
NEXT_QUESTION_RESERVE = 0.6  # 剩下的錢少於這個數，就不開下一題


def forbid_submissions() -> list[str]:
    def blocked(*args, **kwargs):
        raise RuntimeError("試跑禁止交卷或留言")

    names = [n for n in dir(MetaculusClient) if n.startswith(("post_", "_post_")) and n not in READ_ONLY]
    for name in names:
        setattr(MetaculusClient, name, blocked)
    original = requests.sessions.Session.request

    def guarded(self, method, url, *args, **kwargs):
        if "metaculus.com" in str(url) and str(method).upper() != "GET":
            blocked()
        return original(self, method, url, *args, **kwargs)

    requests.sessions.Session.request = guarded
    return names


def key_usage() -> float:
    """OpenRouter 記在這把金鑰上的累計花費（美元）。"""
    return float(xiaowang_budget.key_bill()["usage"])


async def settled_usage(usage, pause: float, checks: int = 8) -> float:
    """帳單會晚到：連續兩次讀到一樣才算數（2026-12-29 只等 20 秒，漏看 0.11 美元）。"""
    last = usage()
    for _ in range(checks):
        await asyncio.sleep(pause)
        now = usage()
        if now == last:
            return now
        last = now
    return last


async def trial(bot, questions, max_usd: float, usage=key_usage, settle: float = 20.0) -> list[dict]:
    start, rows = usage(), []
    # 整場上限交給錢閘：每次呼叫前先扣最高價，所以不會多開一題才發現超支。
    xiaowang_budget.use(xiaowang_budget.Gate(limit=lambda: max_usd, read_spent=lambda: 0.0))
    for question in questions:
        before = usage()
        if max_usd - (before - start) < NEXT_QUESTION_RESERVE:
            print(f"已花 {before - start:.3f} 美元，剩下的不夠再開一題，停。")
            break
        with MonetaryCostManager(max_usd) as cost:
            report = await bot.forecast_question(question, return_exceptions=True)
            estimated = cost.current_usage
        spent = await settled_usage(usage, settle) - before
        failed = isinstance(report, BaseException)
        rows.append(dict(post=question.id_of_post, spent=spent, estimated=estimated, failed=failed))
        print(f"\n=== 題號 {question.id_of_post}｜{type(question).__name__}｜{question.question_text}")
        print(f"小王原本交的：{((question.api_json.get('question') or {}).get('my_forecasts') or {}).get('latest')}")
        print(f"這次的答案：{type(report).__name__ + '：' + str(report)[:600] if failed else report.make_readable_prediction(report.prediction)}")
        if not failed:
            print(f"小錯數：{len(report.errors)}")
        print(f"金鑰實際扣款 {spent:.4f} 美元｜套件估計 {estimated:.4f} 美元")
    print(f"\n合計：{len(rows)} 題，金鑰實際扣款 {usage() - start:.4f} 美元。沒有交卷。")
    return rows


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--posts", required=True)
    parser.add_argument("--max-usd", type=float, default=2.0)
    args = parser.parse_args()
    if xiaowang_model.chosen() not in xiaowang_model.PRESETS:
        parser.error(f"XIAOWANG_MODEL 必須是 {sorted(xiaowang_model.PRESETS)} 其中之一")
    if not 0 < args.max_usd <= 2:
        parser.error("--max-usd 最多 2 美元（吉士核准的上限）")
    posts = [int(p) for p in args.posts.split(",")]
    print(f"交卷函式已封死：{', '.join(forbid_submissions())}")
    from main import FallTemplateBot2026

    client = MetaculusClient()
    questions = [client.get_question_by_post_id(p) for p in posts]
    bot = FallTemplateBot2026(
        research_reports_per_question=1,
        predictions_per_research_report=xiaowang_model.votes(),
        use_research_summary_to_forecast=False,
        publish_reports_to_metaculus=False,
        folder_to_save_reports_to=None,
        skip_previously_forecasted_questions=False,
    )
    print(f"作答模型：{bot.get_llm('default', 'llm').model}")
    asyncio.run(trial(bot, questions, args.max_usd))


if __name__ == "__main__":
    main()
