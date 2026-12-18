"""Paired fixed-policy analysis and off-grid sensitivity for R1."""
import csv, itertools, json, math, random, statistics, sys
from collections import defaultdict
from pathlib import Path

repo = Path(sys.argv[1]).resolve()
sys.path.insert(0, str(repo / 'src'))
from readiness_reservations.simulator import Config, simulate

policies = ('advertisement', 'on_demand', 'artifact_only', 'slot_only')
with (repo / 'results/raw_results.csv').open() as f:
    rows = list(csv.DictReader(f))
groups = defaultdict(dict)
for row in rows:
    key = tuple(float(row[k]) for k in ('dispatch_delay_ms','eviction_rate_per_s','competing_load','reservation_ttl_ms'))+(int(row['seed']),)
    groups[key][row['policy']] = float(row['deadline_satisfaction'])
assert len(groups)==720 and all(len(x)==5 for x in groups.values())
results = {}
for name in policies:
    differences = [100*statistics.mean(vals['joint_reservation']-vals[name] for key,vals in groups.items() if key[-1]==seed) for seed in range(1,31)]
    rng = random.Random(2026)
    means = sorted(statistics.mean(rng.choices(differences,k=30)) for _ in range(10000))
    positives = sum(x>0 for x in differences)
    negatives = sum(x<0 for x in differences)
    n=positives+negatives
    p=min(1,2*sum(math.comb(n,i) for i in range(min(positives,negatives)+1))/2**n)
    results[name]=[statistics.mean(differences),means[250],means[9749],p]
for rank,(name,val) in enumerate(sorted(results.items(),key=lambda kv:kv[1][-1])):
    val.append(min(1,max(min(1,(4-j)*v[3]) for j,(_,v) in enumerate(sorted(results.items(),key=lambda kv:kv[1][3])) if j<=rank)))
sweep=[]
for delay,evict,load in itertools.product((5,20,45),(1,5,12),(.15,.55,.95)):
    cfg=Config(dispatch_delay_ms=delay,eviction_rate_per_s=evict,competing_load=load,reservation_ttl_ms=50)
    diffs=[100*(simulate('joint_reservation',cfg,i).row(cfg)['deadline_satisfaction']-simulate('on_demand',cfg,i).row(cfg)['deadline_satisfaction']) for i in range(101,131)]
    sweep.append([delay,evict,load,statistics.mean(diffs)])
print(json.dumps(dict(paired=results,sensitivity=sweep),indent=2))
