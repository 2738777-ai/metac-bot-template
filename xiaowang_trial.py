"""只看不交卷：用指定模型回答幾題，量每題真正花多少錢。
用法：XIAOWANG_MODEL=gpt-5.1-high python xiaowang_trial.py --posts 47049,47050 --max-usd 2
保險：不發布、交卷的函式換成會報錯的、任何送往 Metaculus 的資料一律擋、花費碰到上限就停。
"""
import argparse
import asyncio
import logging
import os
import sys

import requests
from forecasting_tools import MetaculusClient

import xiaowang_budget
import xiaowang_model

READ_ONLY = {"_post_json_to_questions_while_handling_groups"}  # 只是把讀回來的題目拆開，不連網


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


async def trial(bot, questions, max_usd: float, read_bill=xiaowang_budget.key_bill, pause: float = 15.0) -> list[dict]:
    """試跑和正式小王共用同一把金鑰的每日上限，另外多一個整場上限。"""
    gate, rows = xiaowang_budget.Gate(read_bill=read_bill, run_limit=max_usd), []
    xiaowang_budget.use(gate)
    for question in questions:
        before = gate.booked
        report = await bot.forecast_question(question, return_exceptions=True)
        failed = isinstance(report, BaseException)
        spent = gate.booked - before
        if failed and "這題先不做" in str(report):
            print(f"停：{report}")
            break
        rows.append(dict(post=question.id_of_post, spent=spent, failed=failed))
        print(f"\n=== 題號 {question.id_of_post}｜{type(question).__name__}｜{question.question_text}")
        print(f"小王原本交的：{((question.api_json.get('question') or {}).get('my_forecasts') or {}).get('latest')}")
        print(f"這次的答案：{type(report).__name__ + '：' + str(report)[:600] if failed else report.make_readable_prediction(report.prediction)}")
        if not failed:
            print(f"小錯數：{len(report.errors)}")
        print(f"這題記帳 {spent:.4f} 美元（沒收據的呼叫照最高價算）")
    print(f"\n合計 {len(rows)} 題，沒有交卷。{await gate.settle(pause)}")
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
    for name in ("xiaowang_agent", "xiaowang_model"):  # 試跑要看得到研究員每一步想做什麼
        logging.getLogger(name).setLevel(logging.INFO)
        logging.getLogger(name).addHandler(logging.StreamHandler(sys.stdout))
    print(f"作答模型：{bot.get_llm('default', 'llm').model}")
    asyncio.run(trial(bot, questions, args.max_usd))


if __name__ == "__main__":
    main()
