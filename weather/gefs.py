"""Frozen GEFS forecast design. Naive datetimes in this file denote UTC only."""
from datetime import datetime as DT, date, timedelta as TD, timezone
from zoneinfo import ZoneInfo
import json, hashlib, math, statistics as st
from pathlib import Path
from abacus import usable_run, base_rate, logit, fit, predict, signal, LAG

ROOT=Path(__file__).resolve().parent
RAW=(ROOT/'questions.json').read_bytes()
if hashlib.sha256(RAW).hexdigest()!='b854f6ad920da1de2de765018d9a061f1f59fa90440a8aa583ddb2d9e30e5a6b':
    raise ValueError('unexpected handoff, units or dates')
Q={q['id']:q for q in json.loads(RAW)}
MEMBERS=['c00']+['p%02d'%i for i in range(1,31)]
YEARS=tuple(range(2021,2026))
OFFSETS=(-6,0,6)
H=TD(hours=1)
UNITS={'SNOD':'m','TMP':'K','APCP':'kg/m^2','CSNOW':'fraction'}
RANGES={'SNOD':(0,30),'TMP':(150,350),'APCP':(0,2000),'CSNOW':(0,1)}
def require(ok,why):
    if not ok:raise ValueError(why)

def dates(i,year=2026,offset=0):
    require((year==2026 and offset==0) or (year in YEARS and offset in OFFSETS),'unplanned date')
    q=Q[i]
    t=DT.fromisoformat(q['as_of']).replace(year=year)+TD(days=offset)
    run=usable_run(t.isoformat())
    ds=[date.fromisoformat(d).replace(year=year)+TD(days=offset) for d in q['days']]
    return t,run,ds

def slots(i,ds):
    # (place index, day index, variable, interval end or valid time UTC, overlap fraction)
    places=Q[i].get('any_of',[Q[i]])
    out=[]
    for site,p in enumerate(places):
        for day,d in enumerate(ds):
            midnight=DT(d.year,d.month,d.day)
            if i in (47107,47103,47098,47114):
                out.append((site,day,'TMP' if i==47114 else 'SNOD',midnight+12*H,1.))
                continue
            start=midnight.replace(tzinfo=ZoneInfo(p['tz'])).astimezone(timezone.utc).replace(tzinfo=None)
            if i==47120:start=midnight+6*H # ECCC airport climatological day
            end=start+24*H
            t=start.replace(hour=(start.hour//6)*6)+6*H
            while t<end+6*H:
                weight=(min(t,end)-max(start,t-6*H))/(6*H)
                if weight>0:
                    for var in (['APCP'] if i==47104 else ['APCP','CSNOW']):
                        out.append((site,day,var,t,weight))
                t+=6*H
    return out

def path_value(i,ds,items):
    expected=slots(i,ds)
    require(len(expected)==len(items),'incomplete day')
    d={}
    for (site,day,var,t,w),r in zip(expected,items):
        require((r['site'],r['day'],r['var'],r['valid'],r['unit'])==
                (site,day,var,t.isoformat(),UNITS[var]),'date/site/units')
        x=r['value']
        lo,hi=RANGES[var]
        require(type(x) in (int,float) and lo<=x<=hi,'invalid data')
        d[site,day,t,var]=x
    if i==47114:return items[0]['value']-273.15
    if len(items)==1:return items[0]['value']
    totals={}
    for s,j,v,t,w in expected:
        if v!='APCP':continue
        # Six-hour overlap. Assumed 10:1 snow ratio => 1 cm per mm water.
        factor=1 if i==47104 else d[s,j,t,'CSNOW']
        totals[s,j]=totals.get((s,j),0)+w*d[s,j,t,v]*factor
    return max(totals.values())

def hit(i,v):
    return int(v<Q[i]['cut'] if Q[i]['side']=='lt' else v>=Q[i]['cut'])

def ensemble(i,year,offset,rows):
    asof,run,ds=dates(i,year,offset)
    require(len(rows)==31 and sorted(r['member'] for r in rows)==MEMBERS,'need 31 unique members')
    values={}
    for r in rows:
        require(r['id']==i and r['run']==run.isoformat() and asof-run>=LAG,'late or wrong cycle')
        for a in r['raw']:
            t=DT.fromisoformat(a['valid'])
            require(t-run==H*a['lead'] and 0<a['lead']<=384,'invalid lead')
            if a.get('published'):
                require(run<=DT.fromisoformat(a['published'])<=asof,'unavailable file at forecast time')
        values[r['member']]=path_value(i,ds,r['raw'])
    count=sum(hit(i,x) for x in values.values())
    return dict(members=values,hits=count,frac=count/31,pf=base_rate(count,31))

def combine(history,train,target):
    # Forecast feature: centred log odds of the smoothed member probability.
    # All fitting labels and climatologies predate the target winter.
    p=history
    def z(b,f):return logit(f)-logit(b)
    b=fit([(r['p0'],z(r['p0'],r['pf']),r['y']) for r in train],ridge=2.) if train else 0.
    b=min(1.,b)
    return b,p if b==0 else predict(p,z(p,target),b)

def rates(i,year,ds,actual):
    sample=[]
    for y in range(year-30,year):
        for off in range(-7,8):
            t=tuple(d.replace(year=y)+TD(days=off) for d in ds)
            if t in actual:sample.append(actual[t])
    require(len(sample)>=15,'fewer than 15 complete historical events')
    p0=min(.98,max(.02,base_rate(sum(sample),len(sample))))
    return dict(p0=p0,nhist=len(sample),hist_hits=sum(sample))

def evaluate(i,actual,fc):
    calibration=[]
    for year in (*YEARS,2026):
        for offset in (OFFSETS if year<2026 else (0,)):
            _,run,ds=dates(i,year,offset)
            if (year,offset) not in fc or (year<2026 and tuple(ds) not in actual):continue
            try:row=rates(i,year,ds,actual)
            except ValueError:continue
            prior=[r for r in calibration if r['year']<year]
            pf=fc[year,offset]['pf']
            b,p=combine(row['p0'],prior,pf)
            row.update(id=i,year=year,offset=offset,run=run.isoformat(),day=str(ds[0]),
                pf=pf,p=p,b=b,ntrain=len(prior),hits=fc[year,offset]['hits'])
            if year<2026:
                row['y']=actual[tuple(ds)]
                for label in ['p0','pf','p']:
                    row['score_'+label]=100*math.log(row[label] if row['y'] else 1-row[label])
            calibration.append(row)
    return calibration
