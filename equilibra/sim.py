"""A discrete-event simulation of a load balancer in front of a server fleet.

Time is real (simulated seconds). Requests arrive as a Poisson process, wait in
a server's queue, are served by one of its workers and leave. A server's speed
can change during a run. The balancer sees only what a real one could: how many
requests it has outstanding on each server and how large they were, plus the
latencies of the ones that came back. It never sees a server's speed.

Common random numbers: for a given seed, every strategy faces exactly the same
arrivals, request sizes and service-time noise, so differences come from the
routing, not from luck.
"""

from __future__ import annotations

import heapq
import math
import random
from collections import deque
from dataclasses import dataclass, field

MAX_DURATION = 1200.0


@dataclass(frozen=True)
class ServerSpec:
    name: str
    speed: float = 5.0  # work units per second, per worker
    workers: int = 2
    queue_limit: int = 60  # waiting requests beyond this are rejected
    slowdowns: tuple[tuple[float, float, float], ...] = ()  # (from, until, speed multiplier)

    @property
    def capacity(self) -> float:
        return self.speed * self.workers

    def factor(self, t: float) -> float:
        f = 1.0
        for start, end, multiplier in self.slowdowns:
            if start <= t < end:
                f *= multiplier
        return f


@dataclass(frozen=True)
class Scenario:
    key: str
    title: str
    story: str
    servers: tuple[ServerSpec, ...]
    load: float = 0.7  # average demand as a share of the fleet's full capacity
    sizes: str = "exponential"  # or "heavy"
    surges: tuple[tuple[float, float, float], ...] = ()  # (from, until, traffic multiplier)
    duration: float = 240.0

    def traffic(self, t: float) -> float:
        m = 1.0
        for start, end, multiplier in self.surges:
            if start <= t < end:
                m *= multiplier
        return m


def _fleet(*speeds, slowdowns=None):
    slowdowns = slowdowns or {}
    return tuple(ServerSpec(f"SRV-{i + 1}", s, slowdowns=slowdowns.get(i, ()))
                 for i, s in enumerate(speeds))


SCENARIOS: dict[str, Scenario] = {s.key: s for s in (
    Scenario("steady", "Steady day",
             "Three identical servers and ordinary traffic. Most sensible strategies do well here.",
             _fleet(5, 5, 5), load=0.75),
    Scenario("mixed", "Mixed fleet",
             "An old server, a normal one and a new one three times faster. Counting connections "
             "cannot tell them apart.",
             _fleet(2.5, 5, 7.5), load=0.75),
    Scenario("slowdown", "Noisy neighbour",
             "SRV-2 drops to a fifth of its speed for the middle of the run, then recovers.",
             _fleet(5, 5, 5, 5, slowdowns={1: ((80.0, 160.0, 0.2),)}), load=0.65),
    Scenario("heavy", "Heavy requests",
             "Most requests are tiny but a few are huge (log-normal sizes). Knowing the size helps.",
             _fleet(5, 5, 5), load=0.7, sizes="heavy"),
    Scenario("surge", "Flash crowd",
             "Traffic jumps by 60% in the middle third, pushing the fleet close to its limit.",
             _fleet(5, 5, 5, 5), load=0.55, surges=((80.0, 160.0, 1.6),)),
)}


@dataclass
class Workload:
    arrivals: list[float]
    sizes: list[float]
    noise: list[float]


def make_workload(scenario: Scenario, seed: int, load: float | None = None,
                  duration: float | None = None) -> Workload:
    load = scenario.load if load is None else load
    duration = scenario.duration if duration is None else duration
    if not 0.05 <= load <= 1.2:
        raise ValueError("load must be between 0.05 and 1.2 of capacity")
    if not 5 <= duration <= MAX_DURATION:
        raise ValueError(f"duration must be between 5 and {MAX_DURATION:.0f} seconds")
    rng = random.Random(seed)
    # mean request size is 1 work unit, so requests per second = load x capacity
    base = load * sum(s.capacity for s in scenario.servers)
    peak = base * max([1.0] + [m for _a, _b, m in scenario.surges])
    arrivals, t = [], 0.0
    while True:  # thinning gives a Poisson process whose rate changes with time
        t += rng.expovariate(peak)
        if t >= duration:
            break
        if rng.random() * peak < base * scenario.traffic(t):
            arrivals.append(t)
    if scenario.sizes == "heavy":
        sigma = 1.5
        sizes = [rng.lognormvariate(-sigma * sigma / 2, sigma) for _ in arrivals]
    else:
        sizes = [rng.expovariate(1.0) for _ in arrivals]
    noise = [rng.lognormvariate(-0.25 ** 2 / 2, 0.25) for _ in arrivals]
    return Workload(arrivals, sizes, noise)


@dataclass(frozen=True)
class View:
    """What a balancer may look at for one server."""
    outstanding: int  # requests it has sent there that have not come back
    work: float  # their total size
    true_delay: float | None = None  # only the oracle gets this: its real expected latency


@dataclass
class Run:
    balancer: str
    latencies: list[float] = field(default_factory=list)
    served: list[int] = field(default_factory=list)
    server_latency: list[float] = field(default_factory=list)
    dropped: int = 0
    samples: list[dict] = field(default_factory=list)


class _Live:
    __slots__ = ("spec", "busy", "queue", "outstanding", "work", "finishing")

    def __init__(self, spec: ServerSpec):
        self.spec, self.busy, self.queue = spec, 0, deque()
        self.outstanding, self.work = 0, 0.0
        self.finishing: list[float] = []  # when each request in service will be done

    def expected_latency(self, size: float, now: float, sizes: list[float]) -> float:
        """Exact wait (from real finish times and the queue) plus service at today's speed."""
        rate = self.spec.speed * self.spec.factor(now)
        free = sorted(self.finishing) + [now] * (self.spec.workers - self.busy)
        heapq.heapify(free)
        for queued in self.queue:
            heapq.heappush(free, max(heapq.heappop(free), now) + sizes[queued] / rate)
        return max(free[0], now) - now + size / rate


def percentile(values: list[float], q: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    k = (len(ordered) - 1) * q
    lo = math.floor(k)
    hi = min(lo + 1, len(ordered) - 1)
    return ordered[lo] + (ordered[hi] - ordered[lo]) * (k - lo)


def simulate(scenario: Scenario, balancer, seed: int = 0, load: float | None = None,
             duration: float | None = None, windows: int = 120,
             workload: Workload | None = None) -> Run:
    duration = scenario.duration if duration is None else duration
    work = workload or make_workload(scenario, seed, load, duration)
    servers = [_Live(spec) for spec in scenario.servers]
    balancer.reset(len(servers), seed)
    clairvoyant = getattr(balancer, "clairvoyant", False)
    run = Run(balancer.name, served=[0] * len(servers), server_latency=[0.0] * len(servers))

    heap: list = []  # (time, order, server index, request index)
    order = 0
    contexts: dict[int, object] = {}
    step = duration / windows
    window_end = step
    window = {"latency": [], "routed": [0] * len(servers), "dropped": 0}

    def flush(now: float) -> None:
        nonlocal window_end, window
        while window_end <= now and window_end <= duration + 1e-9:
            run.samples.append({
                "t": round(window_end, 3),
                "outstanding": [s.outstanding for s in servers],
                "speed": [round(s.spec.factor(window_end - 1e-9), 3) for s in servers],
                "routed": window["routed"],
                "p95": percentile(window["latency"], 0.95),
                "completed": len(window["latency"]),
                "dropped": window["dropped"],
            })
            window_end += step
            window = {"latency": [], "routed": [0] * len(servers), "dropped": 0}

    def start(s: int, request: int, now: float) -> None:
        nonlocal order
        live = servers[s]
        live.busy += 1
        rate = live.spec.speed * live.spec.factor(now)
        finish = now + work.sizes[request] / rate * work.noise[request]
        live.finishing.append(finish)
        heapq.heappush(heap, (finish, order, s, request))
        order += 1

    i, n = 0, len(work.arrivals)
    while i < n or heap:
        if heap and (i >= n or heap[0][0] <= work.arrivals[i]):
            now, _o, s, request = heapq.heappop(heap)
            flush(now)
            live = servers[s]
            live.busy -= 1
            live.finishing.remove(now)
            live.outstanding -= 1
            live.work -= work.sizes[request]
            latency = now - work.arrivals[request]
            run.latencies.append(latency)
            run.server_latency[s] += latency
            if now <= duration:
                window["latency"].append(latency)
            balancer.observe(s, latency, contexts.pop(request), now)
            if live.queue:
                start(s, live.queue.popleft(), now)
            continue

        now, request = work.arrivals[i], i
        i += 1
        flush(now)
        size = work.sizes[request]
        views = [
            View(x.outstanding, x.work,
                 x.expected_latency(size, now, work.sizes) if clairvoyant else None)
            for x in servers
        ]
        s, context = balancer.choose(work.sizes[request], views, now)
        live = servers[s]
        if len(live.queue) >= live.spec.queue_limit:
            run.dropped += 1
            window["dropped"] += 1
            balancer.rejected(s, context, now)
            continue
        live.outstanding += 1
        live.work += work.sizes[request]
        run.served[s] += 1
        window["routed"][s] += 1
        contexts[request] = context
        if live.busy < live.spec.workers:
            start(s, request, now)
        else:
            live.queue.append(request)
    flush(duration)
    return run


def summarise(run: Run, scenario: Scenario) -> dict:
    total = len(run.latencies) + run.dropped
    mean = sum(run.latencies) / len(run.latencies) if run.latencies else None
    return {
        "balancer": run.balancer,
        "requests": total,
        "completed": len(run.latencies),
        "dropped": run.dropped,
        "drop_rate": run.dropped / total if total else 0.0,
        "mean": mean,
        "p50": percentile(run.latencies, 0.5),
        "p95": percentile(run.latencies, 0.95),
        "p99": percentile(run.latencies, 0.99),
        "servers": [
            {"name": spec.name, "speed": spec.speed, "share": served / max(1, sum(run.served)),
             "mean": run.server_latency[k] / served if served else None}
            for k, (spec, served) in enumerate(zip(scenario.servers, run.served))
        ],
    }
