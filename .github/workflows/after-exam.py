"""Forecast previously unseen open questions with and without a contract check."""
import hashlib
import json
import math
import os
from pathlib import Path
import random
import runpy
import sys
import time

from datetime import datetime, timezone

WHO = Path(__file__).resolve().parent
RULE = (
    "Before estimating, identify the exact observable event and the cutoff in the rules. "
    "Look for one plausible way the headline could sound true while the actual criteria "
    "would still resolve No. Change your estimate only if that distinction affects this case. "
    "Do not print your analysis."
)
BUDGET = 0.05

def digest(raw):
    return hashlib.sha256(raw).hexdigest()

def main():
    dry_run = sys.argv[1:] == ['--dry-run']
    shared = runpy.run_path(str(WHO / 'qualification-ab.py'))
    key = os.environ.get('OPENROUTER_API_KEY', '').strip()
    if not dry_run and not key:
        raise SystemExit('Missing model credential. No requests.')
    raw = (WHO / 'after-exam-cohort.json').read_bytes()
    seal = (WHO / 'after-exam-cohort.sha256').read_text().strip()
    if digest(raw) != seal:
        raise SystemExit('Cohort seal mismatch. No requests.')
    questions = json.loads(raw)['questions']
    if len(questions) != 8 or len({q['id'] for q in questions}) != 8:
        raise SystemExit('Invalid roster. No requests.')
    now = datetime.now(timezone.utc)
    if any(datetime.fromisoformat(q['close_at']) <= now for q in questions):
        raise SystemExit('A question is past its scheduled close. No requests.')
    jobs = []
    rng = random.Random(5312)
    for q in questions:
        msg = f"As of {q['as_of']}\n\nQuestion\n{q['question']}\n\nResolution rules\n{q['criteria']}"
        if q.get('fine_print'):
            msg += f"\n\nFine print\n{q['fine_print']}"
        for arm in rng.sample(['A','B'], 2):
            prompt = msg if arm == 'A' else msg + '\n\n' + RULE
            bound = ((len(prompt.encode()) + len(shared['SYSTEM'].encode()) + 256) * shared['INPUT_RATE']
                     + shared['MAX_TOKENS'] * shared['OUTPUT_RATE']) / 1e6
            jobs.append((q['id'], arm, prompt, bound))
    ceiling = sum(job[-1] for job in jobs)
    if ceiling > BUDGET:
        raise SystemExit('Estimated charge would exceed the budget. No requests.')
    print(f'Frozen {len(questions)} questions; planned {len(jobs)} calls; ceiling US${ceiling:.5f}', flush=True)
    receipt = []
    stop = None
    for i, (qid, arm, prompt, bound) in enumerate(jobs):
        if i and not dry_run:
            time.sleep(4.1)
        result = {'p': .67, 'cost': 0, 'error': None} if dry_run else shared['ask'](key, prompt)
        result.update(id=qid, arm=arm, prompt_sha256=digest((shared['SYSTEM'] + '\n' + prompt).encode()))
        receipt.append(result)
        print(f"{i + 1}/{len(jobs)} {result['error'] or 'ok'}", flush=True)
        cost = result.get('cost')
        if type(cost) not in (int, float) or not math.isfinite(cost) or not 0 <= cost <= bound:
            stop = result['error'] or 'missing_or_unexpected_cost'
        if result['error'] == 'model_or_provider':
            stop = result['error']
        if stop:
            break
    output = Path('after-exam-receipt')
    output.mkdir()
    payload = {'cohort_sha256': seal, 'kind': 'mock' if dry_run else 'live',
               'model_requested': shared['MODEL'], 'rule': RULE, 'stop': stop, 'rows': receipt}
    data = (json.dumps(payload, sort_keys=True) + '\n').encode()
    (output / 'predictions.json').write_bytes(data)
    (output / 'seal.sha256').write_text(digest(data) + '  predictions.json\n')
    (output / 'cohort.json').write_bytes(raw)
    print(f'AFTER_EXAM_SEAL {digest(data)} requests={len(receipt)} stop={stop}', flush=True)
    for row in receipt:
        print('AFTER_EXAM_PREDICTION ' + json.dumps(row, sort_keys=True), flush=True)
    return 2 if stop else 0


if __name__ == '__main__':
    sys.exit(main())
