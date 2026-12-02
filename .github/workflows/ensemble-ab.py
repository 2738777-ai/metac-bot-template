import base64
import hashlib
import json
import os
from pathlib import Path
import random
import re
from statistics import median
import sys
import time
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

GPT = "openai/gpt-4o-2024-11-20"
CLAUDE = "anthropic/claude-haiku-4.5"
GEMINI = "google/gemini-2.5-flash-lite"
MODELS = {"A": [GPT]*5, "B": [GPT]*3+[CLAUDE, GEMINI]}
PRICES = {GPT: (2.50, 10.0), CLAUDE: (1.0, 5.0), GEMINI: (0.10, 0.40)}
ENDPOINT = "https://openrouter.ai/api/v1/chat/completions"
MAX_TOKENS = 180
TEMPERATURE = 0.3
LIMIT = 0.95
MIN_VALID = 3
MARKER = "The last thing you write"
FINAL = re.compile(r'(?:\*\*)?(?:Final answer\s*:\s*)?(?:\*\*)?Probability(?:\*\*)?\s*:\s*(?:\*\*\s*)?([0-9]+(?:\.[0-9]+)?)\s*%(?:\*\*)?\.?', re.I)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def probability(content):
    lines = [s.strip() for s in content.splitlines() if s.strip() and not re.fullmatch(r'`{3,}\w*', s.strip())]
    if not lines:
        return None
    line = re.sub(r'^(?:[-*+>]\s+|#{1,6}\s+|\d+\.\s+)', '', lines[-1].replace("：", ":")).strip("\"'`“” ")
    match = FINAL.fullmatch(line)
    if not match or float(match[1]) > 100:
        return None
    return min(0.99, max(0.01, float(match[1]) / 100))


def requests_for(cohort, baseline, rules):
    prompts = {arm: [] for arm in MODELS}
    jobs = []
    for q in cohort["questions"]:
        key = q["id"]
        before, marker, after = baseline[key].rpartition(MARKER)
        if not marker:
            raise ValueError("Missing production final-line marker")
        ending = marker + after
        for arm, models in MODELS.items():
            prompt = before + "Fit your entire analysis into at most 45 words, then write the prescribed final line. Use no tools.\n\n"
            if arm == "B":
                prompt += rules + "\n\n"
            prompt += ending
            prompts[arm].append({"id": key, "prompt_sha256": digest(prompt.encode())})
            for slot, model in enumerate(models, 1):
                input_price, output_price = PRICES[model]
                upper_cost = ((len(prompt.encode()) + 256) * input_price + MAX_TOKENS * output_price) / 1e6
                jobs.append((arm, key, slot, model, prompt, upper_cost))
    rng = random.Random(613)
    rng.shuffle(jobs)
    # First four requests exercise both arms and every model; they count in the scores.
    pilot = [next(job for job in jobs if job[0] == arm and job[3] == model)
             for arm, model in (("A", GPT), ("B", CLAUDE), ("B", GEMINI), ("B", GPT))]
    return prompts, pilot + [job for job in jobs if job not in pilot]


def ask(key, model, prompt):
    input_price, output_price = PRICES[model]
    body = {
        "model": model, "messages": [{"role": "user", "content": prompt}],
        "max_tokens": MAX_TOKENS, "temperature": TEMPERATURE,
        "usage": {"include": True},
        "provider": {"require_parameters": True,
                     "max_price": {"prompt": input_price, "completion": output_price, "request": 0}},
    }
    if model == GEMINI:
        body["reasoning"] = {"effort": "none", "exclude": True}
    req = Request(ENDPOINT, data=json.dumps(body).encode(),
                  headers={"Authorization": "Bearer " + key, "Content-Type": "application/json"})
    try:
        with urlopen(req, timeout=32) as response:
            data = json.load(response)
    except HTTPError as e:
        return {"error": "HTTP_" + str(e.code), "cost": None}
    except (URLError, TimeoutError, ValueError):
        return {"error": "transport_or_json", "cost": None}
    choices = data.get("choices") or []
    usage = data.get("usage") or {}
    cost = usage.get("cost")
    p = probability(choices[0].get("message", {}).get("content") or "") if choices else None
    returned = data.get("model")
    if returned != model:
        p = None
    return {"p": p, "cost": cost, "request_id": data.get("id"), "model_returned": returned,
            "provider": data.get("provider"), "input_tokens": usage.get("prompt_tokens"),
            "output_tokens": usage.get("completion_tokens"),
            "error": None if p is not None else ("model_id" if returned != model else "format")}


def save(out, cohort, prompts, results, config):
    out.mkdir()
    files = {}

    def write_json(filename, value):
        files[filename] = (json.dumps(value, ensure_ascii=False, sort_keys=True) + "\n").encode()

    def write_jsonl(filename, rows):
        files[filename] = "".join(json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n" for row in rows).encode()

    write_json("cohort.json", cohort)
    write_json("config.json", config)
    for arm in MODELS:
        write_jsonl(f"prompts_{arm}.jsonl", prompts[arm])
        rows = []
        for q in cohort["questions"]:
            key = q["id"]
            detail = sorted(results.get((arm, key), []), key=lambda row: row["slot"])
            values = [row["p"] for row in detail if row.get("p") is not None]
            rows.append({"id": key, "p": median(values) if len(values) >= MIN_VALID else None, "samples": detail})
        write_jsonl(f"preds_{arm}.jsonl", rows)
    write_json("seal.json", {"files": {name: digest(blob) for name, blob in files.items()}})
    for name, data in files.items():
        (out / name).write_bytes(data)
        if name != "cohort.json":
            encoded = base64.b64encode(data).decode()
            for part in range(0, len(encoded), 1500):
                print(f"ABFILE {name} {part} {encoded[part:part+1500]}", flush=True)


def main():
    sandbox = "--dry-run" in sys.argv[1:]
    key = os.environ.get("OPENROUTER_API_KEY", "").strip()
    rules = "Check evidence before adjusting the base rate." if sandbox else os.environ.get("XIAOWANG_FORECAST_RULES", "").strip()
    if not rules or (not key and not sandbox):
        raise SystemExit("Required credential or forecast lens unavailable. Zero requests made.")
    src = Path(__file__).with_name("ensemble-cohort.json")
    cohort = json.loads(src.read_bytes())
    prompts, jobs = requests_for(cohort, cohort.pop("base_prompts"), rules)
    budget = sum(j[-1] for j in jobs)
    print(f"Plan: {len(cohort['questions'])} questions, {len(jobs)} requests, price ceiling {budget:.6f} USD.", flush=True)
    if budget > LIMIT:
        raise SystemExit("Estimated worst-case charge exceeds the budget. Zero requests made.")
    results = {}
    spent = 0.0
    reserved = 0.0
    stop = None
    started = 0
    for index, (arm, qid, slot, model, prompt, bound) in enumerate(jobs):
        if reserved + bound > LIMIT:
            stop = "budget"
            break
        reserved += bound
        if not sandbox:
            if index:
                time.sleep(1.5)
            result = ask(key, model, prompt)
        else:
            result = {"p": probability("Probability: 52%"), "cost": 0.0, "model_returned": model}
        started += 1
        result.update(slot=slot, model=model)
        results.setdefault((arm, qid), []).append(result)
        cost = result.get("cost")
        if type(cost) in (float, int):
            spent += cost
            if cost > bound or spent > LIMIT:
                stop = "price_mismatch"
                break
        elif not (result.get("error") or "").startswith(("HTTP_429", "HTTP_503", "HTTP_502")):
            stop = result.get("error") or "missing_cost"
            break
        if index < 4 and result.get("p") is None:
            stop = "pilot_" + str(result.get("error"))
            break
        if started % 10 == 0:
            print(f"Requests {started}/{len(jobs)}", flush=True)
    config = {"run_kind": "mock" if sandbox else "live", "models": MODELS, "temperature": TEMPERATURE,
              "max_output_tokens": MAX_TOKENS, "min_valid_per_arm_and_question": MIN_VALID,
              "usd_ceiling": LIMIT, "usd_planned_upper_bound": round(budget, 8),
              "usd_reported": round(spent, 8), "started": started, "planned": len(jobs),
              "unpriced_calls": sum(row.get("cost") is None for rows in results.values() for row in rows),
              "stop": stop, "source_data_sha256": digest(src.read_bytes())}
    save(Path("ensemble-receipt"), cohort, prompts, results, config)
    print(f"Receipt: {started}/{len(jobs)} calls, reported USD {spent:.6f}, stop={stop}.", flush=True)
    if stop:
        sys.exit(2)


if __name__ == "__main__":
    main()
