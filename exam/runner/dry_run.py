"""Offline billing illustration with hypothetical rates, not a tariff or token bound."""
from candidate import verified
from decimal import Decimal as D
from budget import allow
qs=verified()
ns=[len(q['prompt'].encode('utf8')) for q in qs]
print('Prompt UTF-8 bytes, total/minimum/maximum',sum(ns),min(ns),max(ns))
print('Hypothetical per request: UTF-8 byte count + 256 input tokens, 4000 output, USD 0.10/0.50 per million, zero extras.')
prices=[]
for n in ns:
    ok,total=allow(approved=0,spent=0,reserved=0,input_bound=n+256,output_bound=4000,price_in='.10',price_out='.50',extra_bound=0)
    if ok:raise RuntimeError('approval must be zero')
    prices.append(total)
print('Scenario USD, first 20 / next 300 / all',sum(prices[:20]),sum(prices[20:]),sum(prices))
print('NOT authorized. Actual prices and token limits must be verified separately. No API calls.')
