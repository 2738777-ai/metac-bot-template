"""Retain historical observation fields only. Never emit December 2026 labels."""
from gefs import *
from collections import defaultdict
import io,zipfile,csv,gzip

US={47107:('USW00004725','SNWD'),47103:('USW00024153','SNWD'),47098:('USW00014922','SNWD'),47122:('USW00014922','SNOW'),47104:('PMM00078792','PRCP')}
CA=['3031092','3012216','4057152','4016566','5023227']

def take(d):
    return date(1991,12,1)<=d<date(2026,2,1) and ((d.month==12 and d.day>=10) or (d.month==1 and d.day<=7))

def request(url):
    from collect import get
    response=get(url)
    print('station',url,len(response.content),flush=True)
    return response.content

def ghcn(station):
    for base in ['https://www.ncei.noaa.gov/pub/data/ghcn/daily/all/','https://noaa-ghcn-pds.s3.amazonaws.com/ghcnd-all/']:
        url=base+station+'.dly'
        try:
            lines=request(url).decode('ascii').splitlines()
            require(lines[0][:11]==station,'station')
            break
        except Exception as e:print('GHCN',str(e)[:180])
    else:return
    for line in lines:
        if line[:11]!=station or line[17:21] not in ('SNWD','SNOW','PRCP'):continue
        y,m=int(line[11:15]),int(line[15:17])
        if m not in (1,12) or y<1991 or y>2026:continue
        for n in range(31):
            d=date(y,m,n+1)
            if not take(d):continue
            cell=line[21+n*8:29+n*8]; value=int(cell[:5])
            if cell[6]!=' ' or value<0:continue
            yield [str(d),station,line[17:21],0 if cell[5]=='T' else value,cell[5:],url]

def panama():
    for year in range(1991,2027):
        url=f'https://noaa-gsod-pds.s3.amazonaws.com/{year}/78792099999.csv'
        try:
            for r in csv.DictReader(io.StringIO(request(url).decode())):
                d=date.fromisoformat(r['DATE'])
                if not take(d) or r['STATION']!='78792099999':continue
                flag=r['PRCP_ATTRIBUTES'].strip();pc=float(r['PRCP'])
                if flag in ('I','') or not 0<=pc<99:continue
                yield [str(d),'78792099999','PRCP_IN',pc,flag,url]
        except Exception as e:print('GSOD',year,str(e)[:140])

def rome():
    name='ITM00016245-data.txt'
    for base in ['https://www.ncei.noaa.gov/data/integrated-global-radiosonde-archive/access/data-por/','https://www.ncei.noaa.gov/pub/data/igra/data/data-por/']:
        url=base+name+'.zip'
        try:
            lines=zipfile.ZipFile(io.BytesIO(request(url))).read(name).decode('ascii').splitlines();break
        except Exception as e:print('IGRA',str(e)[:170])
    else:return
    keep=False
    for line in lines:
        if line.startswith('#'):
            a=line.split();keep=False
            if a[0]!='#ITM00016245' or a[4] not in ('12','00'):continue
            d=date(*map(int,a[1:4]));keep=take(d);hour=a[4]
        elif keep and line[9:15].strip()=='85000':
            t=int(line[22:27])
            if -1000<t<800:
                yield [str(d),'ITM00016245','T850_'+hour,t,line[27],url];keep=False

def canada(station):
    for first,last in [(1991,2000),(2001,2010),(2011,2020),(2021,2025)]:
        url=f'https://api.weather.gc.ca/collections/climate-daily/items?CLIMATE_IDENTIFIER={station}&datetime={first}-12-01/{last+1}-01-08&limit=5000&f=json'
        try:
            obj=json.loads(request(url));features=obj['features']
            if len(features)<obj.get('numberMatched',0):print('truncated',station,first)
            for item in features:
                r=item['properties'];d=date.fromisoformat(r['LOCAL_DATE'][:10])
                if not take(d) or str(r['CLIMATE_IDENTIFIER'])!=station:continue
                for var in ('TOTAL_SNOW','TOTAL_PRECIPITATION','TOTAL_PRECIP'):
                    flag=r.get(var+'_FLAG');value=r.get(var)
                    if flag=='T':value=0
                    if flag=='M' or value is None:continue
                    if float(value)>=0:yield [str(d),station,var,float(value),flag,url]
                    break
        except Exception as e:print('ECCC',station,first,str(e)[:165])

def capture():
    from collect import OUT, ThreadPoolExecutor
    groups=[(ghcn,s) for s in sorted({v[0] for v in US.values()})]+[(canada,s) for s in CA]+[(rome,None),(panama,None)]
    def run(x):
        f,arg=x
        try:return list(f(arg) if arg else f())
        except Exception as e:print('incomplete source',f.__name__,str(e)[:200]);return []
    with ThreadPoolExecutor(max_workers=4) as pool,gzip.open(OUT/'stations.jsonl.gz','wt') as dst:
        for key,group in zip(groups,pool.map(run,groups)):
            print('rows',key[0].__name__,key[1],len(group))
            for row in group:print(json.dumps(row),file=dst)

def observed(rows):
    table=defaultdict(dict)
    for day,site,var,value,flag,url in rows:
        d=date.fromisoformat(day);require(take(d),'observation date')
        table[d][site,var]=value
    out={i:{} for i in Q}
    for d,rec in table.items():
        for i,key in US.items():
            if i==47122:
                nextday=d+TD(days=1)
                if key in rec and key in table.get(nextday,{}):out[i][d,nextday]=int(max(rec[key],table[nextday][key])>=3)
            elif i==47104:
                if key in rec:out[i][d,]=int(rec[key]>=10)
                elif ('78792099999','PRCP_IN') in rec:out[i][d,]=int(rec['78792099999','PRCP_IN']*25.4>=1.)
            elif key in rec:out[i][d,]=int(rec[key]>=25) # GHCN rounds an inch to 25 mm
        for hour in ['12','00']:
            key=('ITM00016245','T850_'+hour)
            if key in rec:out[47114][d,]=int(rec[key]<0);break
        vals=[next((rec[s,v] for v in ('TOTAL_SNOW','TOTAL_PRECIPITATION','TOTAL_PRECIP') if (s,v) in rec),None) for s in CA]
        if None not in vals:out[47120][d,]=int(max(vals)>=2)
    return out
if __name__=='__main__':capture()
