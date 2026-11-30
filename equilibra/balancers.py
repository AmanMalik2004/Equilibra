"""Routing strategies, from naive to learned.

Every strategy implements choose() and may learn in observe(). Apart from the
oracle, none of them reads View.true_delay: they have to infer server speed,
if at all, from the latencies they observe.
"""

from __future__ import annotations

import random

import numpy as np


class Balancer:
    name = "balancer"
    label = ""
    blurb = ""

    def reset(self, servers: int, seed: int) -> None:
        self.n = servers
        self.rng = random.Random(seed * 7919 + 17)

    def choose(self, size, views, now):
        raise NotImplementedError

    def observe(self, server, latency, context, now) -> None:
        pass

    def rejected(self, server, context, now) -> None:
        pass

    def _fewest(self, keys) -> int:
        best = min(keys)
        return self.rng.choice([k for k, v in enumerate(keys) if v == best])


class RoundRobin(Balancer):
    name, label = "round-robin", "Round robin"
    blurb = "Takes turns. Ignores everything."

    def reset(self, servers, seed):
        super().reset(servers, seed)
        self.next = 0

    def choose(self, size, views, now):
        s = self.next
        self.next = (s + 1) % self.n
        return s, None


class Random(Balancer):
    name, label = "random", "Random"
    blurb = "Picks any server."

    def choose(self, size, views, now):
        return self.rng.randrange(self.n), None


class LeastConnections(Balancer):
    name, label = "least-connections", "Least connections"
    blurb = "Fewest requests in flight. What version 1's model learned to copy."

    def choose(self, size, views, now):
        return self._fewest([v.outstanding for v in views]), None


class PowerOfTwo(Balancer):
    name, label = "power-of-two", "Power of two choices"
    blurb = "Looks at two random servers and takes the less busy one."

    def choose(self, size, views, now):
        a, b = self.rng.sample(range(self.n), 2)
        return (a if views[a].outstanding <= views[b].outstanding else b), None


class LeastWork(Balancer):
    name, label = "least-work", "Least work"
    blurb = "Smallest total size in flight. Knows request sizes, not server speeds."

    def choose(self, size, views, now):
        return self._fewest([round(v.work, 9) for v in views]), None


class PeakEwma(Balancer):
    """Finagle and Linkerd's balancer: recent latency times queue length."""

    name, label = "peak-ewma", "Peak EWMA"
    blurb = "Recent latency per server, times requests in flight."
    decay = 10.0  # seconds

    def reset(self, servers, seed):
        super().reset(servers, seed)
        self.cost = [0.0] * servers
        self.stamp = [0.0] * servers

    def _current(self, s, now):
        # an idle server's estimate drifts back towards zero, so it gets retried
        return self.cost[s] * np.exp(-(now - self.stamp[s]) / self.decay)

    def choose(self, size, views, now):
        known = [c for c in self.cost if c > 0]
        default = sum(known) / len(known) if known else 1.0
        scores = [
            (self._current(s, now) or default) * (v.outstanding + 1) for s, v in enumerate(views)
        ]
        return self._fewest(scores), None

    def observe(self, server, latency, context, now):
        current = self._current(server, now)
        weight = np.exp(-(now - self.stamp[server]) / self.decay)
        # "peak": jump straight up to a slow reading, decay down from it
        self.cost[server] = latency if latency > current else current * weight + latency * (1 - weight)
        self.stamp[server] = now


class Learned(Balancer):
    """Learns, per server, how latency depends on what is queued there.

    For each server a linear model predicts latency from
    [1, requests in flight, work in flight, size of this request], fitted online
    by recursive least squares with forgetting, so it tracks a server whose
    speed changes. The request goes where the predicted latency is lowest. A
    small share of traffic explores, so a server that recovers is noticed.
    """

    name, label = "learned", "Learned (online RLS)"
    blurb = "Predicts each server's latency from what it has observed, and adapts."
    forgetting = 0.995
    explore = 0.03
    warmup = 8

    def reset(self, servers, seed):
        super().reset(servers, seed)
        self.w = np.zeros((servers, 4))
        self.p = np.stack([np.eye(4) * 100.0 for _ in range(servers)])
        self.seen = [0] * servers

    @staticmethod
    def _features(view, size):
        return np.array([1.0, view.outstanding, view.work, size])

    def predict(self, views, size) -> list[float]:
        return [max(0.0, float(self.w[s] @ self._features(v, size))) for s, v in enumerate(views)]

    def choose(self, size, views, now):
        if min(self.seen) < self.warmup or self.rng.random() < self.explore:
            # not enough evidence yet (or exploring): fall back to least work
            s = self._fewest([round(v.work, 9) for v in views]) if min(self.seen) < self.warmup \
                else self.rng.randrange(self.n)
        else:
            s = self._fewest([round(p, 9) for p in self.predict(views, size)])
        return s, self._features(views[s], size)

    def observe(self, server, latency, x, now):
        p, lam = self.p[server], self.forgetting
        px = p @ x
        gain = px / (lam + x @ px)
        self.w[server] += gain * (latency - self.w[server] @ x)
        self.p[server] = (p - np.outer(gain, px)) / lam
        self.seen[server] += 1


class Oracle(Balancer):
    """Cheats: sees inside every server (real speed, real finish times of the work in
    progress) and sends each request where it will finish soonest. Greedy, so not
    provably optimal, but a ceiling no real balancer can reach."""

    name, label = "oracle", "Oracle (sees inside servers)"
    blurb = "Knows real speeds and when current work will finish. Unattainable; shows what is left to gain."
    clairvoyant = True

    def choose(self, size, views, now):
        return self._fewest([round(v.true_delay, 9) for v in views]), None


BALANCERS: dict[str, type[Balancer]] = {
    cls.name: cls
    for cls in (RoundRobin, Random, LeastConnections, PowerOfTwo, LeastWork, PeakEwma, Learned, Oracle)
}


def make_balancer(name: str) -> Balancer:
    if name not in BALANCERS:
        raise ValueError(f"unknown strategy {name!r}: choose from {', '.join(BALANCERS)}")
    return BALANCERS[name]()
