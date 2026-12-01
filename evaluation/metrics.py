"""Reference estimators for repeated independent full-dialogue trials."""
from math import comb
from statistics import mean

def pass_at_k(n: int, c: int, k: int) -> float:
    if not (0 <= c <= n and 1 <= k <= n):
        raise ValueError('Require 0 <= c <= n and 1 <= k <= n')
    return 1 - comb(n-c, k)/comb(n,k)

def pass_power_k(n: int, c: int, k: int) -> float:
    if not (0 <= c <= n and 1 <= k <= n):
        raise ValueError('Require 0 <= c <= n and 1 <= k <= n')
    return comb(c,k)/comb(n,k)

def aggregate(results: dict[str, list[bool]], k: int) -> dict:
    """One equally weighted value per scenario; missing/invalid runs must be resolved upstream."""
    if not results or any(not runs or any(type(x) is not bool for x in runs) for runs in results.values()):
        raise ValueError('Provide nonempty completed boolean trials for every scenario')
    counts=[(len(runs),sum(runs)) for runs in results.values()]
    return {'scenarios':len(counts),'attempts':sum(n for n,c in counts),
            'task_success_macro':mean(c/n for n,c in counts),
            f'pass@{k}':mean(pass_at_k(n,c,k) for n,c in counts),
            f'pass^{k}':mean(pass_power_k(n,c,k) for n,c in counts)}

def groundedness(supported: int, contradicted: int, unsupported: int) -> float | None:
    counts=(supported,contradicted,unsupported)
    if any(type(x) is not int or x<0 for x in counts): raise ValueError('Nonnegative counts required')
    return supported/sum(counts) if sum(counts) else None

if __name__=='__main__':
    from math import isclose
    assert isclose(pass_at_k(5,4,3),1)
    assert isclose(pass_power_k(5,4,3),.4)
    assert pass_at_k(5,0,2)==0 and pass_power_k(5,5,3)==1
    assert aggregate({'a':[True,False],'b':[True,True]},1)['task_success_macro']==.75
    assert groundedness(4,1,0)==.8 and groundedness(0,0,0) is None
    print('Metric self-tests passed; no model was called.')
