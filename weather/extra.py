"""Supplement only. No change to the pre-registered gate or sealed predictions."""
from stations import CA,take,observed,request
from gefs import *
from collections import Counter,defaultdict
import gzip,csv,sys
OUT=Path('out')
# Official ECCC airport composite climate stations. Auxiliary sites are never
# silently identified with the station IDs in the original question.
AUX={'4057152':'4057165','4016566':'4016699','5023227':'502S001'}

def retrieve():
    with gzip.open(OUT/'canada_full.jsonl.gz','wt') as dst:
        for s in CA+list(AUX.values()):
            for first,last in [(2011,2020),(2021,2025)]:
                url=f'https://api.weather.gc.ca/collections/climate-daily/items?CLIMATE_IDENTIFIER={s}&datetime={first}-12-01/{last+1}-01-08&limit=5000&f=json'
                try:
                    rows=json.loads(request(url))['features'];count=Counter()
                    for feature in rows:
                        r=feature['properties'];d=date.fromisoformat(r['LOCAL_DATE'][:10])
                        if not take(d) or str(r['CLIMATE_IDENTIFIER'])!=s:continue
                        subset={k:v for k,v in r.items() if 'PRECIP' in k or 'SNOW' in k or k in ('STATION_NAME','CLIMATE_IDENTIFIER','LOCAL_DATE','STN_ID')}
                        subset['url']=url;subset['coords']=feature['geometry']['coordinates']
                        print(json.dumps(subset),file=dst)
                        count.update(k for k,v in subset.items() if k.startswith('TOTAL_') and v is not None)
                    print(s,first,len(rows),dict(count))
                except Exception as e:print('unavailable',s,first,str(e)[:220])

def series(file,include_aux):
    table=defaultdict(dict)
    for r in map(json.loads,gzip.open(file)):
        d=date.fromisoformat(r['LOCAL_DATE'][:10]);s=str(r['CLIMATE_IDENTIFIER'])
        for var in ['TOTAL_SNOW','TOTAL_PRECIPITATION','TOTAL_PRECIP']:
            if r.get(var+'_FLAG')=='M':continue
            value=0 if r.get(var+'_FLAG')=='T' else r.get(var)
            if value is not None and float(value)>=0:
                table[d][s]=float(value);break
    out={}
    for d,r in table.items():
        vals=[r.get(s,r.get(AUX.get(s)) if include_aux else None) for s in CA]
        if None not in vals:out[d,]=int(max(vals)>=2)
    return out

if __name__=='__main__':
    if sys.argv[1:]==['--offline']:
        fc={(int(r['year']),int(r['offset'])):dict(pf=float(r['pf']),hits=int(r['hits'])) for r in csv.DictReader((OUT/'members.csv').open()) if r['id']=='47120'}
        for flag in [False,True]:
            a=series(OUT/'canada_full.jsonl.gz',flag)
            data=evaluate(47120,a,fc)
            print('auxiliary',flag,'days',len(a),'rows',len(data))
            (OUT/('sensitivity_CA_aux.json' if flag else 'sensitivity_CA_exact.json')).write_text(json.dumps(data,indent=2))
    elif len(sys.argv)==1:retrieve()
    else:raise ValueError('option')
