"""Validate receipts, not outcomes. Offline, no external services or teacher."""
import json,sys,hashlib
from decimal import Decimal as D
from pathlib import Path
from candidate import verified, vote, stress, filled
MODEL='openai/gpt-6-luna'
def pairs(items):
    if len(items)!=len(dict(items)):raise ValueError('duplicate JSON keys')
    return dict(items)
def parse(b):
    return [json.loads(line,object_pairs_hook=pairs) for line in b.splitlines()]
def check(rows,*,pilot=True):
    expected=verified()[:20 if pilot else 320]
    if len(rows)!=len(expected):raise ValueError('missing or extra receipt')
    totals={k:D(0) for k in 'AB'}
    bad={k:0 for k in 'AB'}
    seen={};stats={};settings=set()
    for n,(r,q) in enumerate(zip(rows,expected),1):
        if not isinstance(r,dict) or type(r.get('rep'))!=int or any(r.get(k)!=q[k] for k in ('id','arm','rep','sha','ticket_sha')) or r.get('prompt',q['prompt'])!=q['prompt']:
            raise ValueError('wrong order, duplicate, stale prompt or ticket')
        if r.get('model')!=MODEL or not filled(r.get('settings')) or 'answer' not in r:raise ValueError('bad receipt')
        settings.add(r['settings'])
        if len(settings)!=1:raise ValueError('settings mismatch')
        if type(r.get('usd')) not in (int,float,str):raise ValueError('missing cost')
        try:usd=D(str(r['usd']))
        except ArithmeticError as e:raise ValueError('invalid cost') from e
        if not usd.is_finite() or not 0<=usd<=1 or usd.as_tuple().exponent < -18:raise ValueError('invalid USD')
        arm=r['arm']; key=(r['id'],arm,r['rep'])
        totals[arm]+=usd
        if sum(totals.values())>1:raise ValueError('over USD 1')
        try:
            seen[key]=vote(r['answer'],arm)
            if arm=='B':stats[key]=stress(r['answer'])
        except (ValueError,TypeError,KeyError,ArithmeticError,AttributeError):
            seen[key]=None
            bad[arm]+=1
        if n==20 and sum(bad.values())>1:raise ValueError('STOP: more than one invalid vote in first 20')
    return seen,bad,totals,stats
if __name__=='__main__':
    blob=Path(sys.argv[1]).read_bytes()
    _,bad,cost,_=check(parse(blob))
    print('First 20 only. Invalid',bad,'reported USD',cost,'SHA256',hashlib.sha256(blob).hexdigest())
    print('Format check only. Verify billing, remaining cost bounds and approval separately.')
