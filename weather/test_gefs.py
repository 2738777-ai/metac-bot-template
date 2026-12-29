import unittest,copy
from gefs import *
def raw(i):
    asof,run,ds=dates(i)
    return [dict(id=i,run=run.isoformat(),member=m,raw=[dict(site=s,day=d,var=v,
        unit=UNITS[v],value=273.15 if v=='TMP' else 0,valid=t.isoformat(),
        published=(run+5*H).isoformat(),lead=int((t-run)/H)) for s,d,v,t,w in slots(i,ds)]) for m in MEMBERS]
class T(unittest.TestCase):
    def test_seven(self):
        for i in Q:
            self.assertEqual(ensemble(i,2026,0,raw(i))['hits'],0)
            for y in YEARS:
                for o in OFFSETS:
                    _,run,ds=dates(i,y,o)
                    self.assertEqual([(t-run)/H for s,d,v,t,w in slots(i,ds)],[a['lead'] for a in raw(i)[0]['raw']])
    def test_reject(self):
        for key,bad in [('unit','cm'),('valid','2026-12-24T12:00:00'),('published','2026-12-17T00:00:00'),('lead',6),('value',float('nan'))]:
            r=raw(47107);r[0]['raw'][0][key]=bad
            with self.assertRaises(ValueError):ensemble(47107,2026,0,r)
        for key,bad in [('run','2026-12-15T00:00:00'),('member','p01')]:
            r=raw(47107);r[0][key]=bad
            with self.assertRaises(ValueError):ensemble(47107,2026,0,r)
        with self.assertRaises(ValueError):ensemble(47107,2026,0,raw(47107)[:-1])
    def test_joint(self):
        for i in [47120,47122]:
            r=raw(i)
            for x in r[0]['raw']:x['value']=1
            self.assertEqual(ensemble(i,2026,0,r)['hits'],1)
            for x in r[1]['raw']:x['value']=1 if x['var']=='CSNOW' else Q[i]['cut']*.2
            self.assertEqual(ensemble(i,2026,0,r)['hits'],1)
    def test_rain(self):
        s=slots(47104,dates(47104)[2])
        self.assertEqual(len(s),5);self.assertAlmostEqual(sum(x[-1] for x in s),4)
        self.assertAlmostEqual(s[0][-1],1/6)
    def test_fit(self):
        tr=[dict(p0=.4,pf=.9,y=0)]*4
        self.assertEqual(combine(.4,tr,.8),(0.,.4))
        self.assertLessEqual(combine(.4,[dict(p0=.4,pf=.9,y=1)]*10,.9)[0],1)
    def test_history(self):
        i=47107
        data={(date(y,12,d),):int(y==2025) for y in range(1990,2026) for d in range(1,32)}
        fc={(y,o):dict(pf=.6,hits=19) for y in (*YEARS,2026) for o in (OFFSETS if y!=2026 else (0,))}
        rows=evaluate(i,data,fc)
        self.assertTrue(all(r['hist_hits']==0 and r['ntrain']==(r['year']-2021)*3 for r in rows[:-1]))
        self.assertNotIn('y',rows[-1]);self.assertEqual(rows[-1]['ntrain'],15)
if __name__=='__main__':unittest.main()
