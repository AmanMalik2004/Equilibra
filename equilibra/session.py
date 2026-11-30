"""Everything the web console asks for, behind handle(command) -> reply.

The browser runs this file with Pyodide; the tests run it natively.
"""

from __future__ import annotations

import json

from equilibra.balancers import BALANCERS, make_balancer
from equilibra.sim import SCENARIOS, make_workload, simulate, summarise


def _scenario(key):
    if key not in SCENARIOS:
        raise ValueError(f"unknown scenario {key!r}")
    return SCENARIOS[key]


def _rounded(value, places=4):
    return None if value is None else round(value, places)


def _summary(run, scenario):
    s = summarise(run, scenario)
    for key in ("mean", "p50", "p95", "p99"):
        s[key] = _rounded(s[key])
    s["drop_rate"] = round(s["drop_rate"], 4)
    for server in s["servers"]:
        server["share"] = round(server["share"], 4)
        server["mean"] = _rounded(server["mean"])
    return s


class Session:
    def cmd_catalogue(self):
        return {
            "scenarios": [
                {"key": s.key, "title": s.title, "story": s.story, "load": s.load,
                 "duration": s.duration, "servers": [
                     {"name": x.name, "speed": x.speed, "workers": x.workers} for x in s.servers]}
                for s in SCENARIOS.values()
            ],
            "balancers": [{"key": b.name, "label": b.label, "blurb": b.blurb} for b in BALANCERS.values()],
        }

    def cmd_run(self, scenario="steady", balancer="learned", seed=1, load=None, duration=None):
        scn = _scenario(scenario)
        run = simulate(scn, make_balancer(balancer), int(seed), load, duration)
        for sample in run.samples:
            sample["p95"] = _rounded(sample["p95"])
        return {"scenario": scenario, "seed": int(seed), "summary": _summary(run, scn),
                "samples": run.samples}

    def cmd_compare(self, scenario="steady", seed=1, load=None, duration=None):
        scn = _scenario(scenario)
        work = make_workload(scn, int(seed), load, duration)
        results = []
        for name in BALANCERS:
            run = simulate(scn, make_balancer(name), int(seed), load, duration, workload=work)
            results.append({**_summary(run, scn),
                            "p95_over_time": [_rounded(x["p95"]) for x in run.samples],
                            "t": [x["t"] for x in run.samples]})
        return {"scenario": scenario, "seed": int(seed), "requests": len(work.arrivals),
                "results": results}

    def handle(self, command: dict) -> dict:
        args = dict(command)
        name = args.pop("cmd", "")
        method = getattr(self, f"cmd_{name}", None)
        if method is None:
            return {"ok": False, "error": f"unknown command {name!r}"}
        try:
            return {"ok": True, "cmd": name, **method(**args)}
        except (ValueError, TypeError) as error:
            return {"ok": False, "cmd": name, "error": str(error)}

    def handle_json(self, text: str) -> str:
        return json.dumps(self.handle(json.loads(text)))
