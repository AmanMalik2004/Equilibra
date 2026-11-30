"""Every strategy on every scenario, over many seeds, on identical workloads."""

from __future__ import annotations

import math
import statistics
import time

from equilibra.balancers import BALANCERS, make_balancer
from equilibra.sim import SCENARIOS, make_workload, simulate, summarise


def _interval(values):
    """Mean and a 95% confidence half-width (normal approximation)."""
    mean = statistics.mean(values)
    half = 1.96 * statistics.stdev(values) / math.sqrt(len(values)) if len(values) > 1 else 0.0
    return round(mean, 4), round(half, 4)


def run(seeds: int = 20, log=None) -> dict:
    started = time.time()
    table = []
    for scenario in SCENARIOS.values():
        per = {name: [] for name in BALANCERS}
        for seed in range(seeds):
            work = make_workload(scenario, seed)
            for name in BALANCERS:
                result = simulate(scenario, make_balancer(name), seed, workload=work)
                per[name].append(summarise(result, scenario))
        for name, runs in per.items():
            p95, p95_ci = _interval([r["p95"] for r in runs])
            p99, p99_ci = _interval([r["p99"] for r in runs])
            mean, _ = _interval([r["mean"] for r in runs])
            row = {
                "scenario": scenario.key, "balancer": name, "seeds": seeds,
                "p95": p95, "p95_ci": p95_ci, "p99": p99, "p99_ci": p99_ci, "mean": mean,
                "drop_rate": round(statistics.mean(r["drop_rate"] for r in runs), 5),
            }
            table.append(row)
            if log:
                log(row)
    return {"generated": time.strftime("%Y-%m-%d"), "seeds": seeds, "rows": table,
            "seconds": round(time.time() - started)}
