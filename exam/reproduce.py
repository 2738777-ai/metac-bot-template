"""Rebuild without labels. Argument: 04 runner/cases.jsonl. Print only hashes."""
import hashlib, json, re, sys
from pathlib import Path
root=Path(__file__).resolve().parent
def digest(b):return hashlib.sha256(b).hexdigest()
def clean(i,s):
    if i=='47103':
        # Preserve only the historical climatology sentence. No purported future observations.
        a=s.index('Historically, Missoula')
        return s[a:s.index(' However, actual',a)]
    if i=='47107':s=s.split('### Current Status')[0]
    if i=='46831':
        s=s.replace('* **Current Answer:** **YES**','').replace('**Has it happened yet?** **Yes.** ','')
    # Never dereference URLs. Remove opaque redirect tokens and links in both arms.
    s=re.sub(r'https?://[^\s)]+','',s)
    s=re.sub(r'(?im)^\s*[-*]?\s*\[\d+\]\(\)\s*$','',s)
    s=re.sub(r'(?i)[#*\s]*Sources:?\**\s*$','',s)
    return s.strip()
def render(raw):
    if digest(raw)!='22245a04a6e2f75cb8af6c6d54414eae5eb9e368bfca5eaccfb601347bfca73c':raise ValueError('wrong 04 cases')
    rules=dict(l.split(' ',1) for l in (root/'criteria.txt').read_text(encoding='utf8').splitlines())
    cases=[];audit=[]
    for l in raw.splitlines():
        row=json.loads(l)
        if set(row)!={'id','question','research','as_of'}:raise ValueError('unexpected input')
        i=row['id']
        c={k:row[k] for k in ('id','question','as_of')}
        c.update(criteria=rules.pop(i),research=clean(i,row['research']))
        audit.append(dict(id=i,source=f'https://www.metaculus.com/questions/{i}/',
                          criteria_sha256=digest(c['criteria'].encode()),
                          original_research_sha256=digest(row['research'].encode()),
                          research_sha256=digest(c['research'].encode())))
        cases.append(c)
    if rules or len(cases)!=32:raise ValueError('mapping')
    return [('runner/cases.jsonl',cases),('sources.jsonl',audit)]
if __name__=='__main__':
    for name,rows in render(Path(sys.argv[1]).read_bytes()):
        data=''.join(json.dumps(c,ensure_ascii=False)+'\n' for c in rows).encode()
        path=root/name
        if not path.exists():path.write_bytes(data)
        if path.read_bytes()!=data:raise ValueError(name)
        print(name,digest(data))
