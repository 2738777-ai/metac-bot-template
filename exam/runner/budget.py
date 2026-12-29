"""Pre-call check. All figures in USD or tokens. No default authority to spend."""
from decimal import Decimal as D
def allow(*,approved,spent,reserved,input_bound,output_bound,price_in,price_out,extra_bound):
    vals=[D(str(x)) for x in (approved,spent,reserved,input_bound,output_bound,price_in,price_out,extra_bound)]
    if any(not v.is_finite() or v<0 for v in vals):raise ValueError('invalid amount')
    auth,used,pending,ni,no,pi,po,other=vals
    if min(ni,no,pi,po)<=0:raise ValueError('missing bound or price')
    upper=(ni*pi+no*po)/D(1000000)+other
    return (used+pending+upper<=min(D(1),auth)),upper
