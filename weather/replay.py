"""Run from weather/. Use python replay.py --offline to verify a saved out/ without network."""
import gzip,sys,csv
from collections import defaultdict
from gefs import *
from stations import observed
OUT=Path('out')

def stream(name):
    with gzip.open(OUT/(name+'.jsonl.gz'),'rt') as f:
        for line in f:yield json.loads(line)

def proxy_events(ids):
    for i in ids:
        for year in range(2020,2026):
            for o in range(-13,14):
                ds=[date.fromisoformat(d).replace(year=year)+TD(days=o) for d in Q[i]['days']]
                yield i,year,o,ds,None

def short_proxy(ids,offline):
    data=defaultdict(dict)
    if not ids:return data
    events=list(proxy_events(ids))
    if not offline:
        from collect import acquire
        acquire(events,'proxy',True)
    raw={(r['id'],r['year'],r['offset']):r for r in stream('proxy_raw')}
    for i,year,o,ds,_ in events:
        items=raw[i,year,o]['raw']
        if None in items:continue
        require(all(x['lead']==6 for x in items),'proxy lead')
        data[i][tuple(ds)]=hit(i,path_value(i,ds,items))
    return data

def csv_save(name,rows):
    with (OUT/(name+'.csv')).open('w',newline='') as f:
        w=csv.DictWriter(f,fieldnames=list(dict.fromkeys(k for r in rows for k in r)))
        w.writeheader();w.writerows(rows)

def main(offline):
    if not offline:
        from stations import capture
        capture()
    obs=observed(stream('stations'))
    hist=list((y,o) for y in YEARS for o in OFFSETS)
    need=[i for i in Q if any(tuple(dates(i,y,o)[2]) not in obs[i] for y,o in hist) or len(obs[i])<50]
    print('station counts', {i:len(obs[i]) for i in Q},'separate proxy series',need)
    if not offline:
        from collect import collect
        for y in (2026,*reversed(YEARS)):collect(y)
    proxy=short_proxy(need,offline)
    series=[];skipped=[];sealed=[];members=[];allobs=[]
    for y in (*YEARS,2026):
        raw=defaultdict(list)
        for r in stream(str(y)+'_raw'):
            require(r['year']==y,'wrong year')
            raw[r['id'],r['offset']].append(r)
        for i in Q:
            for o in OFFSETS if y<2026 else (0,):
                try:
                    rr=raw[i,o]
                    require(all(None not in r['raw'] for r in rr),'missing field')
                    en=ensemble(i,y,o,rr)
                except ValueError as e:
                    skipped.append(dict(id=i,year=y,offset=o,reason=str(e)));continue
                members.append(dict(id=i,year=y,offset=o,**en['members'],hits=en['hits'],frac=en['frac'],pf=en['pf']))
    for i in Q:
        fc={(r['year'],r['offset']):r for r in members if r['id']==i}
        for label,actual in [('station',obs[i]),('proxy_f006',proxy.get(i,{}))]:
            for days,v in sorted(actual.items()):allobs.append(dict(id=i,source=label,days='/'.join(map(str,days)),y=v))
            rows=evaluate(i,actual,fc)
            for r in rows:
                r['source']=label
                r['train_winters']=len({q['year'] for q in rows if q['year']<r['year']})
                if r['year']<2026:
                    r['delta']=r['score_p']-r['score_p0'];series.append(r)
                elif not any(s['id']==i for s in sealed):sealed.append(r)
    test=[r for r in series if r['source']=='station' and r['year']>=2023 and r['train_winters']>=2]
    winters={y:[r['delta'] for r in test if r['year']==y] for y in (2023,2024,2025)}
    gaps=[(i,y) for i in Q for y in winters if sum(r['id']==i and r['year']==y for r in test)<2]
    means={year:st.mean(v) if v else None for year,v in winters.items()}
    avg=st.mean(r['delta'] for r in test) if test else None
    gate='INCOMPLETE' if gaps else ('PASS' if avg>0 and sum(v>0 for v in means.values())>=2 else 'FAIL')
    report=dict(gate=gate,eligible=len(test),means=means,average=avg,gaps=gaps,complete_ensembles=len(members),sealed=len(sealed),skipped=skipped)
    print(report)
    for name,vals in [('members',members),('calibration',series),('observations',allobs),('sealed',sealed)]:csv_save(name,vals)
    (OUT/'gate.json').write_text(json.dumps(report,indent=2))
    print('sealed SHA256',hashlib.sha256((OUT/'sealed.csv').read_bytes()).hexdigest())
    require(len(sealed)==len(Q),'incomplete seven-question replay')
if __name__=='__main__':
    require(sys.argv[1:] in ([],['--offline']),'unexpected option')
    main('--offline' in sys.argv)
