"""Dry run with artificial labels. No teacher key required."""
import unittest,hashlib,math,copy,json
import score
from candidate import verified,simulate,stress,vote,validate,cases,digest
from pilot import check,parse,MODEL
from budget import allow
A=dict(note='synthetic',basis='judgment',branches=[dict(label='low',w=1,p=.4)])
rev=dict(assumption='unchanged schedule',change='delayed schedule',branch='low',alt_p=.1)
B=dict(A,reverse=rev)
mix=dict(B,reverse=dict(rev,alt_p=.9),branches=[dict(label='low',w=.6,p=.2),dict(label='high',w=.4,normal=dict(mean=10,sd=1,cutoff=10,side='gt'))])
qs=verified()
rows=[dict(**q,model=MODEL,settings='fixture only',usd=.001,answer=A if q['arm']=='A' else B) for q in qs]
ids=list(dict.fromkeys(r['id'] for r in qs))
dummy={k:dict(group='demo',sample='test',p=.4,y=i%2) for i,k in enumerate(ids)}
def patch(i=0,**change):
    r=rows.copy();r[i]=dict(r[i],**change);return r
def spoil(keys,n,arm='A',obj=None):
    return [dict(r,answer=obj) if r['id'] in keys and r['arm']==arm and r['rep']<=n else r for r in rows]
def counted(rs):
    return score.aggregate(check(rs,pilot=False)[0],dummy)
class Tests(unittest.TestCase):
    def test_material(self):
        self.assertEqual((len(qs),len(ids),len(set(q['sha'] for q in qs)),len(set(q['ticket_sha'] for q in qs))),(320,32,64,320))
        for i,c in enumerate(cases()):
            for q in qs[i*10:i*10+10]:
                self.assertEqual(q['id'],c['id'])
                self.assertEqual(q['sha'],digest(q['prompt'].encode()))
                m=json.loads(q['prompt'].split('\nArchived material:\n')[1])
                self.assertEqual(m,{k:c[k] for k in ('question','as_of','criteria','research')})
                for x in ('Current Answer:', '2026, has passed','http://','https://','"score":','"y":','"resolution":','"actual_result":'):
                    self.assertNotIn(x,q['prompt'])
    def test_reverse(self):
        self.assertAlmostEqual(vote(mix,'B'),.32)
        self.assertAlmostEqual(simulate(mix),.32,delta=.006)
        self.assertAlmostEqual(stress(mix)['alternate'],.74)
        self.assertTrue(stress(mix)['flip'])
        self.assertFalse(stress(B)['flip'])
        self.assertTrue(stress(dict(B,reverse=dict(rev,alt_p=.5)))['tie'])
        for obj in [A,dict(B,reverse=None)]+[dict(B,reverse=dict(rev,**z)) for z in (dict(alt_p=.4),dict(alt_p=True),dict(change=''),dict(branch='other'),dict(alt_p=2))]:
            with self.assertRaises(ValueError):validate(obj,'B')
    def test_rounding(self):
        for w in [.98,1.0]:self.assertEqual(vote(dict(A,branches=[dict(label='x',w=w,p=.4)]),'A'),.4)
        for w in [.33,.34]:
            self.assertAlmostEqual(vote(dict(B,branches=[dict(label=k,w=w,p=.4) for k in ('low','x','y')]),'B'),.4)
        for w in [.32,.35]:
            with self.assertRaises(ValueError):validate(dict(B,branches=[dict(label=k,w=w,p=.4) for k in ('low','x','y')]),'B')
    def test_equal(self):
        o,l=counted(rows)
        self.assertEqual((len(o),l,score.summary(o)['mean']),(32,[],0))
    def test_invalid(self):
        for obj in (None,mix,dict(A,extra=1),dict(A,branches=[None]))+tuple(dict(A,branches=[dict(label='x',w=1,p=p)]) for p in ['0.4',True,10**400,float('nan'),float('inf'),-1]):
            self.assertEqual(len(counted(spoil(ids[2:3],2,obj=obj))[0]),32)
        self.assertEqual(len(counted(spoil(ids[2:4],3,'B'))[0]),30)
        with self.assertRaises(ValueError):counted(spoil(ids[2:5],3))
        self.assertEqual(sum(check(spoil(ids[2:4],3),pilot=False)[2].values()),score.check(rows,pilot=False)[2]['A']*2)
    def test_pilot(self):
        self.assertEqual(sum(check(patch(answer=None)[:20])[1].values()),1)
        with self.assertRaises(ValueError):check(spoil(ids[:1],2)[:20])
        with self.assertRaises(ValueError):counted(spoil(ids[:1],2))
        with self.assertRaises(ValueError):check(rows[:19])
    def test_receipts(self):
        for change in [dict(sha='x'),dict(ticket_sha='x'),dict(prompt='x'),dict(rep=True),dict(settings='other'),dict(model='other'),dict(usd=True),dict(usd=-1),dict(usd='NaN'),dict(usd='0.68100000000001')]:
            with self.assertRaises(ValueError):counted(patch(**change))
        for bad in (rows[:-1],rows+[rows[0]],[rows[1]]+rows[1:]):
            with self.assertRaises(ValueError):counted(bad)
        self.assertEqual(len(counted(patch(usd='0.681'))[0]),32)
        with self.assertRaises(ValueError):parse(b'{"a":1,"a":2}')
    def test_budget(self):
        args=dict(spent=0,reserved=0,input_bound=2500,output_bound=4000,price_in=.10,price_out=.50,extra_bound=0)
        self.assertFalse(allow(approved=0,**args)[0])
        self.assertTrue(allow(approved=1,**dict(args,spent=.99775))[0])
        self.assertFalse(allow(approved=3,**dict(args,spent=.99,reserved=.01))[0])
        self.assertFalse(allow(approved=.1,**dict(args,spent=.099))[0])
if __name__=='__main__':unittest.main(verbosity=2)
