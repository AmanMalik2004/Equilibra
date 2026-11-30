# Equilibra

**A load-balancing simulator that compares eight routing strategies, including one that learns
each server's speed from the latencies it sees.**

**[Open the console in your browser →](https://amanmalik2004.github.io/Equilibra/)**

![The Equilibra console: SRV-2 is running at a fifth of its speed and the learned router has moved traffic away from it](docs/screenshot.png)

A load balancer decides which server gets each request. Simple rules such as "take turns" or
"fewest connections" work well when servers are identical. Equilibra asks what happens when they
are not: when one machine is older, when one slows down mid-run, when some requests are a hundred
times bigger than others. It simulates each situation in real (simulated) time and replays it on
a mixing-desk console: one channel strip per server, with LED queue meters and a fader for each
server's share of traffic.

## What is in it

- **A discrete-event simulator.** Requests arrive as a Poisson process, wait in a server's queue,
  are served by one of its workers, and are dropped if the queue is full. Servers can differ in
  speed and can slow down during a run. Every strategy faces **identical traffic** for a given seed.
- **Eight strategies.** Round robin, random, least connections, power of two choices, least work,
  Peak EWMA (the latency-aware balancer used by Finagle and Linkerd), a **learned** router, and an
  **oracle** that cheats by seeing inside every server, to show how much is left to gain.
- **The learned router.** For each server it fits an online linear model (recursive least squares
  with forgetting, written from scratch in NumPy) that predicts latency from what is queued there.
  It sends each request where the predicted latency is lowest, keeps learning, and explores 3% of
  the time so it notices when a slow server recovers. It never sees a server's speed: it has to
  infer it.
- **Five scenarios**: steady day, mixed fleet, noisy neighbour (a server slows to a fifth of its
  speed), heavy-tailed requests and a flash crowd.
- **A console** that runs the actual Python simulator in your browser (Pyodide) and replays any
  run, plus a shootout that runs all eight strategies on the same traffic.

## Run it

```bash
python -m venv .venv
# Windows: .venv\Scripts\activate      macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt
python -m equilibra serve              # http://127.0.0.1:8030 (opens by itself)
python -m equilibra compare mixed      # every strategy on one scenario, in the terminal
python -m equilibra benchmark          # the table below, about 2 minutes
```

## Results

95th-percentile latency in milliseconds over 20 seeds, mean ± 95% confidence interval (lower is
better; [`eval/benchmark.json`](eval/benchmark.json) has p99, means and drop rates).

| Scenario | Round robin | Least connections | Power of two | Peak EWMA | **Learned** | Oracle (cheats) |
|---|---|---|---|---|---|---|
| Steady day | 1087 ±34 | 804 ±28 | 838 ±27 | 853 ±28 | **790 ±27** | 758 ±30 |
| Mixed fleet | 13385 ±240 | 959 ±32 | 1076 ±30 | 862 ±33 | **748 ±32** | 717 ±31 |
| Noisy neighbour | 2225 ±344 | 819 ±15 | 913 ±26 | 822 ±20 | **812 ±19** | 736 ±18 |
| Heavy requests | 4024 ±812 | **1466 ±253** | 1574 ±225 | 1744 ±235 | 1572 ±266 | 1324 ±217 |
| Flash crowd | 1445 ±165 | 910 ±111 | 958 ±107 | 947 ±108 | **902 ±112** | 859 ±111 |

What this shows:

- **Mixed fleet: the learned router cuts p95 latency by 22% against least connections** (748 vs
  959 ms; the intervals do not overlap). Counting connections cannot tell a fast server from a slow
  one; the learned model works it out from latencies, and gets within 5% of the oracle.
- **Noisy neighbour:** p95 is a tie, but the slowest 1% of requests improve a lot. p99 is 1293 ms
  for the learned router against 1792 ms for least connections (28% lower).
- **Steady day and flash crowd:** effectively a tie; the differences are inside the error bars.
- **Heavy requests:** least connections stays best. The learned router uses a linear model and does
  not capture how two workers absorb one huge request, so the result is honestly not a win.
- Round robin and random lose 5–10% of requests on uneven fleets because the slow server's queue
  overflows.

## What was wrong in version 1

- `python main.py`, the documented way to run it, crashed: `average_reponse_time` was misspelt.
- There was no time in the simulation. Arrival times and durations were generated and never used,
  and a server's load went up by one per request and down by a coin flip.
- The "AI" balancer was a decision tree trained to imitate least connections. Measured on 20,000
  random states, it chose a least-loaded server 97.1% of the time, so it could only ever match least
  connections, never beat it. Its fourth input, `request_rate`, was random noise (importance 0.017).
- Nothing was seeded, so every comparison changed from run to run; the trained model was loaded
  with `pickle`; Flask ran with `debug=True`.

The original code is in the git history, and the course documents (SRS, report, UML) are in
[`docs/coursework`](docs/coursework).

## Layout

```
equilibra/  sim.py (simulator, scenarios), balancers.py (the eight strategies),
            session.py (what the console calls), benchmark.py, cli.py
web/        the console: index.html, app.js, worker.js (runs Python via Pyodide)
tests/      pytest, including the boundary-value cases from the course test plan
```

## Limitations

- It is a simulation. Real servers have caches, garbage-collection pauses, network latency and
  retries that are not modelled.
- Service time is fixed when a request starts, so a slowdown does not affect requests already
  running.
- The balancer is assumed to know each request's size (a real one might know the endpoint or
  payload size instead). Strategies that do not use it are unaffected.
- The oracle is greedy, so it is a strong reference rather than a proven optimum.
