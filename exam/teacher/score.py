"""Score only after raw receipts are sealed. The original key is external."""
from pathlib import Path
import sys,random,hashlib,json,statistics as st,math
BASE=Path(__file__).resolve().parent
sys.path.insert(0,str(BASE.parent/'runner'))
from pilot import check,parse
KEY_SHA='db5b9ebfd13bccfec8270e623f06a28998eaca8aca5863d1da448629ffb86cfa'
def aggregate(seen,ans):
    if set(ans)!={k[0] for k in seen}:raise ValueError('key mismatch')
    out=[];lost=[]
    for k,x in ans.items():
        good={arm:[v for j in range(1,6) if (v:=seen[k,arm,j]) is not None] for arm in 'AB'}
        if min(map(len,good.values()))<3:
            lost.append(k)
            continue
        a,b=[st.median(good[arm]) for arm in 'AB']
        y=x['y']
        def lp(p):return 100*math.log(p if y else 1-p)
        out.append(dict(id=k,group=x['group'],sample=x['sample'],a=a,b=b,
                        countA=len(good['A']),countB=len(good['B']),d=lp(b)-lp(a),
                        vs_old=lp(b)-lp(x['p']),a_vs_old=lp(a)-lp(x['p']),
                        bs_a=(a-y)**2,bs_b=(b-y)**2,bs_old=(x['p']-y)**2))
    if len(lost)>2:raise ValueError(f'no conclusion: more than two pairs lost {lost}')
    return out,lost
def assess(rows,key_path):
    seen,bad,cost,stats=check(rows,pilot=False)
    raw=Path(key_path).read_bytes()
    if hashlib.sha256(raw).hexdigest()!=KEY_SHA:raise ValueError('wrong 04 key')
    out,lost=aggregate(seen,json.loads(raw))
    print('Invalid',bad,'pairs excluded',lost,'reported USD including invalid/excluded',cost)
    print('All valid B votes',len(stats),{k:sum(s[k] for s in stats.values()) for k in ('flip','multi','tie')})
    print('B multi fraction',sum(s['multi'] for s in stats.values())/len(stats))
    return out,cost
def summary(out,field='d'):
    d=sorted(r[field] for r in out); n=len(d)
    rand=random.Random(1229)
    bs=sorted(st.fmean(rand.choices(d,k=n)) for _ in range(5000))
    return dict(n=n,mean=st.fmean(d),sum_delta=sum(d),without_best=sum(d[:-1]) if n>1 else None,
                without_best_two=sum(d[:-2]) if n>2 else None,
                Brier_A=st.fmean(r['bs_a'] for r in out),Brier_B=st.fmean(r['bs_b'] for r in out),
                Brier_old=st.fmean(r['bs_old'] for r in out),mean_interval=[bs[124],bs[4874]])
if __name__=='__main__':
    if len(sys.argv)!=4:raise SystemExit('usage: score.py responses.jsonl sealed_sha256 path/to/04/teacher/key.json')
    data=Path(sys.argv[1]).read_bytes()
    if hashlib.sha256(data).hexdigest()!=sys.argv[2]:raise ValueError('response seal mismatch')
    out,cost=assess(parse(data),sys.argv[3])
    print('Response SHA256',sys.argv[2])
    for r in out:print(json.dumps(r,ensure_ascii=False))
    for fld,label in [('d','B-A'),('a_vs_old','A-old'),('vs_old','B-old')]:
        print(label,'All',summary(out,fld))
        for field in ['group','sample']:
            for g in sorted(set(r[field] for r in out)):
                print(label,g,summary([r for r in out if r[field]==g],fld))
    print('Exploratory. Check billing and a new closed round separately.')
