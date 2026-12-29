"""Read NOAA GEFS on AWS via anonymous, bounded range GETs. UTC throughout."""
from gefs import *
from collections import defaultdict, Counter
from concurrent.futures import ThreadPoolExecutor
from email.utils import parsedate_to_datetime
import threading, gzip, time, requests, sys
import eccodes as ec

OUT=Path('out'); OUT.mkdir(exist_ok=True)
local=threading.local()
lock=threading.Lock()

def get(url,span=None):
    if not hasattr(local,'session'):
        local.session=requests.Session()
        local.session.trust_env=False
    for attempt in range(3):
        try:
            r=local.session.get(url,headers={'Range':'bytes='+span} if span else {},timeout=(6,18),allow_redirects=False)
            if r.status_code in (403,404):raise FileNotFoundError(str(r.status_code)+' '+url)
            r.raise_for_status()
            require(r.status_code==(206 if span else 200),'unexpected HTTP response '+str(r.status_code))
            if span:
                pos=r.headers['Content-Range'].split('/')[0]
                require(pos=='bytes '+span or (span.endswith('-') and pos.startswith('bytes '+span)),'byte range')
            return r
        except requests.RequestException:
            if attempt==2:raise
            time.sleep(.5+attempt)

def object_url(run,m,lead,part):
    res='25' if part=='s' else '50'
    return f'https://noaa-gefs-pds.s3.amazonaws.com/gefs.{run:%Y%m%d}/{run:%H}/atmos/pgrb2{part}p{res.rstrip("0")}/ge{m}.t{run:%H}z.pgrb2{part}.0p{res}.f{lead:03}'

def locate(idx,var,lead):
    rows=[x.split(':') for x in idx.splitlines() if x.count(':')>=5]
    for j,r in enumerate(rows):
        if r[3]!=var or r[4]!=('850 mb' if var=='TMP' else 'surface'):continue
        if var in ('APCP','CSNOW') and not r[5].startswith(f'{lead-6}-{lead} hour'):continue
        end=next((int(x[1])-1 for x in rows[j+1:] if int(x[1])>int(r[1])), '')
        return r[1]+'-'+str(end),':'.join(r[:6])
    return None

def read_message(body,run,m,lead,var,points):
    require(body[:4]==b'GRIB' and body[-4:]==b'7777','bad GRIB')
    g=ec.codes_new_from_message(body)
    try:
        k=lambda name:ec.codes_get(g,name)
        require(k('dataDate')==int(run.strftime('%Y%m%d')) and k('dataTime')==run.hour*100,'cycle')
        require(k('endStep')==lead and k('stepUnits')==1,'lead')
        if ec.codes_is_defined(g,'perturbationNumber'):require(k('perturbationNumber')==int(m[1:]),'member')
        if var in ('APCP','CSNOW'):require(k('startStep')==lead-6,'not 6h')
        code=(k('discipline'),k('parameterCategory'),k('parameterNumber'))
        require(code=={'TMP':(0,0,0),'SNOD':(0,1,11),'APCP':(0,1,8),'CSNOW':(0,1,195)}[var],str((var,code)))
        if var=='TMP':require(k('level')==850 and k('typeOfLevel')=='isobaricInhPa','pressure')
        u=k('units')
        require(u in {'TMP':['K'],'APCP':['kg m**-2','kg m-2','kg/m^2'],'SNOD':['m'],'CSNOW':['1','(0 - 1)','Proportion','Numeric','(Code table 4.222)','unknown','(0 or 1)','0-1','(0 - 1) (Code table 4.222)']}[var],str((var,u)))
        values={}
        for lat,lon in points:
            z=ec.codes_grib_find_nearest(g,lat,lon%360)[0]
            require(z['distance']<45 and RANGES[var][0]<=z['value']<=RANGES[var][1],'grid or value')
            values[lat,lon]=dict(grid=[z['lat'],z['lon']],value=z['value'],source_unit=u)
        return values
    finally:ec.codes_release(g)

def fetch(task):
    (run,m,lead),targets=task
    ans=[]; errors=[]; cache={}
    for var,points in targets.items():
        try:
            for part in ('abs' if var=='SNOD' else 'ab'):
                url=object_url(run,m,lead,part)
                if url not in cache:
                    try:cache[url]=get(url+'.idx').text
                    except FileNotFoundError as e:cache[url]=''; missing=str(e)
                match=locate(cache[url],var,lead)
                if match:break
            if not match:
                raise ValueError('no '+var+' '+(missing if not any(cache.values()) else str([x for s in cache.values() for x in s.splitlines() if ':'+var+':' in x][:3])))
            span,line=match
            response=get(url,span)
            when=response.headers.get('Last-Modified')
            stamp=parsedate_to_datetime(when).astimezone(timezone.utc).replace(tzinfo=None).isoformat() if when else None
            with lock:values=read_message(response.content,run,m,lead,var,points)
            meta=dict(url=url,span=span,index=line,sha256=hashlib.sha256(response.content).hexdigest(),published=stamp,lead=lead,unit=UNITS[var],var=var,valid=(run+lead*H).isoformat())
            for point,refs in points.items():
                for key,j,s,d in refs:
                    ans.append((key,j,dict(**meta,site=s,day=d,**values[point])))
        except Exception as e:errors.append([str(run),m,lead,var,type(e).__name__,str(e)[:310]])
    return ans,errors

def build(events,proxy=False):
    work=defaultdict(lambda:defaultdict(lambda:defaultdict(list))); rows={}
    for i,y,o,ds,cycle in events:
        for m in (['c00'] if proxy else MEMBERS):
            key=(i,y,o,m); fields=slots(i,ds)
            rows[key]=dict(id=i,year=y,offset=o,run=cycle.isoformat() if cycle else None,member=m,raw=[None]*len(fields))
            for j,(s,d,v,t,w) in enumerate(fields):
                site=Q[i].get('any_of',[Q[i]])[s]
                run=t-6*H if proxy else cycle
                work[run,m,int((t-run)/H)][v][site['lat'],site['lon']].append((key,j,s,d))
    return rows,work

def acquire(events,label,proxy=False):
    rows,work=build(events,proxy); errors=[]; count=0
    print(label,len(work),'objects',DT.now(timezone.utc),flush=True)
    def save(results):
        nonlocal count
        for records,problems in results:
            for key,j,r in records:rows[key]['raw'][j]=r;count+=1
            for e in problems:
                if len(errors)<3 or (e[3],e[-1]) not in {(t[3],t[-1]) for t in errors[:10]} and len(errors)<10:print('error',e,flush=True)
                errors.append(e)
    with ThreadPoolExecutor(max_workers=12) as pool:
        checks=[x for x in work.items() if x[0][1]=='c00'][:16]
        save(pool.map(fetch,checks))
        print('probe',count,'values',len(errors),'errors',flush=True)
        if count:
            seen={x[0] for x in checks}
            save(pool.map(fetch,[x for x in work.items() if x[0] not in seen]))
        else:errors.append(['probe failed, remaining requests skipped'])
    for suffix,records in [('raw',rows.values()),('errors',errors)]:
        with gzip.open(OUT/(label+'_'+suffix+'.jsonl.gz'),'wt') as f:
            for r in records:print(json.dumps(r,separators=(',',':')),file=f)
    print(label,'values',count,'errors',len(errors),flush=True)
    return rows

def collect(year):
    events=[]
    for i in Q:
        for o in ((0,) if year==2026 else OFFSETS):
            _,cycle,ds=dates(i,year,o);events.append((i,year,o,ds,cycle))
    rows=acquire(events,str(year))
    for i,y,o,ds,run in events:
        try:
            data=[rows[i,y,o,m] for m in MEMBERS]
            require(all(None not in r['raw'] for r in data),'missing data')
            result=ensemble(i,y,o,data)
            print('complete',i,y,o,result['hits'],flush=True)
        except Exception as e:print('excluded',i,y,o,str(e)[:120],flush=True)
if __name__=='__main__':
    for year in map(int,sys.argv[1:]):collect(year)
