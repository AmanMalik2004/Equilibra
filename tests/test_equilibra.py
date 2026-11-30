"""Tests, including the boundary-value and equivalence-class cases from the course's
testing plan, rewritten for the new simulator."""

import json
import sys
import threading
import urllib.error
import urllib.request
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from equilibra.balancers import BALANCERS, Learned, make_balancer  # noqa: E402
from equilibra.cli import server  # noqa: E402
from equilibra.session import Session  # noqa: E402
from equilibra.sim import (  # noqa: E402
    MAX_DURATION, SCENARIOS, Scenario, ServerSpec, View, make_workload, percentile, simulate,
    summarise,
)


def tiny(speeds=(5, 5), **kwargs):
    servers = tuple(ServerSpec(f"S{i}", s) for i, s in enumerate(speeds))
    return Scenario("t", "t", "t", servers, **{"duration": 60.0, **kwargs})


# ---- the workload -----------------------------------------------------------

def test_same_seed_same_workload():
    a, b = make_workload(SCENARIOS["mixed"], 3), make_workload(SCENARIOS["mixed"], 3)
    assert a.arrivals == b.arrivals and a.sizes == b.sizes and a.noise == b.noise
    assert make_workload(SCENARIOS["mixed"], 4).arrivals != a.arrivals


def test_arrival_rate_matches_the_requested_load():
    scenario = tiny(load=0.5, duration=1000.0)
    work = make_workload(scenario, 0)
    # capacity 2 servers x 5 speed x 2 workers = 20 work/s, mean size 1 -> 10 req/s
    assert len(work.arrivals) / 1000 == pytest.approx(10, rel=0.05)
    assert sum(work.sizes) / len(work.sizes) == pytest.approx(1.0, rel=0.06)


def test_surge_raises_traffic_only_inside_its_window():
    work = make_workload(tiny(load=0.4, duration=300.0, surges=((100.0, 200.0, 2.0),)), 0)
    inside = sum(100 <= t < 200 for t in work.arrivals)
    outside = sum(t < 100 for t in work.arrivals)
    assert inside / outside == pytest.approx(2.0, rel=0.15)


# boundary values for the inputs, as in the original test plan
@pytest.mark.parametrize("load,ok", [(0.04, False), (0.05, True), (1.2, True), (1.21, False)])
def test_load_boundaries(load, ok):
    if ok:
        make_workload(tiny(), 0, load=load)
    else:
        with pytest.raises(ValueError):
            make_workload(tiny(), 0, load=load)


@pytest.mark.parametrize("duration,ok", [(4.9, False), (5, True), (MAX_DURATION, True),
                                         (MAX_DURATION + 1, False)])
def test_duration_boundaries(duration, ok):
    if ok:
        make_workload(tiny(), 0, duration=duration)
    else:
        with pytest.raises(ValueError):
            make_workload(tiny(), 0, duration=duration)


# ---- the simulator ----------------------------------------------------------

@pytest.mark.parametrize("name", BALANCERS)
def test_every_request_is_accounted_for(name):
    scenario = SCENARIOS["slowdown"]
    work = make_workload(scenario, 2)
    run = simulate(scenario, make_balancer(name), 2, workload=work)
    assert len(run.latencies) + run.dropped == len(work.arrivals)
    assert sum(run.served) == len(run.latencies)
    assert all(latency > 0 for latency in run.latencies)
    assert len(run.samples) == 120


def test_runs_are_reproducible():
    a = simulate(SCENARIOS["heavy"], make_balancer("power-of-two"), 5)
    b = simulate(SCENARIOS["heavy"], make_balancer("power-of-two"), 5)
    assert a.latencies == b.latencies


def test_latency_is_at_least_the_service_time():
    scenario = tiny(load=0.05)
    work = make_workload(scenario, 0)
    run = simulate(scenario, make_balancer("round-robin"), 0, workload=work)
    # almost no queueing at 5% load: latency is size / speed x noise
    expected = sorted(s / 5 * n for s, n in zip(work.sizes, work.noise))
    assert sorted(run.latencies)[: len(expected) // 2] == pytest.approx(
        expected[: len(expected) // 2], rel=1e-9)


def test_overload_drops_requests_instead_of_queueing_for_ever():
    run = simulate(tiny(load=1.2, duration=200.0), make_balancer("round-robin"), 0)
    assert run.dropped > 0


def test_slow_server_is_reported_slow():
    run = simulate(SCENARIOS["slowdown"], make_balancer("round-robin"), 0)
    middle = [s for s in run.samples if 80 < s["t"] <= 160]
    assert all(s["speed"][1] == 0.2 for s in middle)
    assert all(s["speed"][1] == 1.0 for s in run.samples if s["t"] <= 80)


def test_percentile():
    assert percentile([], 0.5) is None
    assert percentile([1, 2, 3, 4], 0.5) == 2.5
    assert percentile([5], 0.99) == 5


# ---- the strategies ---------------------------------------------------------

def test_round_robin_takes_turns():
    rr = make_balancer("round-robin")
    rr.reset(3, 0)
    assert [rr.choose(1, [View(0, 0)] * 3, 0)[0] for _ in range(7)] == [0, 1, 2, 0, 1, 2, 0]


def test_least_connections_picks_the_emptiest():
    lc = make_balancer("least-connections")
    lc.reset(3, 0)
    assert lc.choose(1, [View(4, 4), View(1, 9), View(2, 1)], 0)[0] == 1


def test_only_the_oracle_is_given_the_truth():
    seen = []

    class Spy(Learned):
        def choose(self, size, views, now):
            seen.extend(v.true_delay for v in views)
            return super().choose(size, views, now)

    simulate(tiny(), Spy(), 0)
    assert seen and all(value is None for value in seen)


def test_learned_model_recovers_server_speeds():
    """Fed latencies from a slow and a fast server, RLS should learn that the
    same work takes three times longer on the slow one."""
    model = Learned()
    model.reset(2, 0)
    import random

    rng = random.Random(0)
    for _ in range(400):
        for server, speed in ((0, 2.0), (1, 6.0)):
            view = View(rng.randint(0, 6), rng.uniform(0, 6))
            size = rng.uniform(0.1, 3)
            latency = (view.work + size) / speed
            model.observe(server, latency, model._features(view, size), 0)
    slow, fast = model.predict([View(3, 3.0), View(3, 3.0)], 1.0)
    assert slow == pytest.approx(2.0, rel=0.05) and fast == pytest.approx(4 / 6, rel=0.05)


def test_learning_beats_counting_connections_on_a_mixed_fleet():
    scenario = SCENARIOS["mixed"]
    p95 = {}
    for name in ("least-connections", "learned", "oracle"):
        runs = [summarise(simulate(scenario, make_balancer(name), seed), scenario)["p95"]
                for seed in range(4)]
        p95[name] = sum(runs) / len(runs)
    assert p95["oracle"] <= p95["learned"] < p95["least-connections"]


# ---- the console's interface -------------------------------------------------

def test_session_commands():
    session = Session()
    catalogue = session.handle({"cmd": "catalogue"})
    assert len(catalogue["scenarios"]) == len(SCENARIOS) and len(catalogue["balancers"]) == 8
    run = session.handle({"cmd": "run", "scenario": "steady", "balancer": "learned", "seed": 1,
                          "duration": 30})
    assert run["ok"] and run["summary"]["completed"] > 0 and len(run["samples"]) == 120
    compare = json.loads(session.handle_json(
        '{"cmd": "compare", "scenario": "mixed", "seed": 2, "duration": 30}'))
    assert {r["balancer"] for r in compare["results"]} == set(BALANCERS)
    for bad in ({"cmd": "run", "scenario": "nope"}, {"cmd": "run", "balancer": "magic"},
                {"cmd": "run", "load": 9}, {"cmd": "explode"}):
        assert session.handle(bad)["ok"] is False


def test_local_server_serves_the_page_and_package_but_nothing_else():
    httpd = server(0)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{httpd.server_address[1]}"
    try:
        assert b"Equilibra" in urllib.request.urlopen(f"{base}/").read()
        assert b"class Session" in urllib.request.urlopen(f"{base}/equilibra/session.py").read()
        for bad in ("/equilibra/../README.md", "/README.md", "/equilibra/x.txt"):
            with pytest.raises(urllib.error.HTTPError):
                urllib.request.urlopen(base + bad)
    finally:
        httpd.shutdown()
