"""Command line: python -m equilibra <command>"""

from __future__ import annotations

import argparse
import functools
import json
import socket
import sys
import threading
import time
import urllib.request
import webbrowser
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from equilibra import __version__
from equilibra.balancers import BALANCERS
from equilibra.session import Session
from equilibra.sim import SCENARIOS

ROOT = Path(__file__).resolve().parent.parent


class _Handler(SimpleHTTPRequestHandler):
    """Serves web/ plus the Python package and results the page loads."""

    extensions_map = {**SimpleHTTPRequestHandler.extensions_map, ".js": "text/javascript",
                      ".py": "text/x-python"}
    shared = {"/equilibra/": ROOT / "equilibra", "/eval/": ROOT / "eval"}

    def translate_path(self, path):
        clean = path.split("?")[0].split("#")[0]
        for prefix, folder in self.shared.items():
            if clean.startswith(prefix):
                name = clean[len(prefix):]
                if "/" not in name and "\\" not in name and name.endswith((".py", ".json")):
                    return str(folder / name)
                return str(folder / "missing")
        return super().translate_path(path)

    def end_headers(self):
        self.send_header("Cache-Control", "no-cache")
        super().end_headers()

    def log_message(self, *args):
        pass


def port_in_use(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.settimeout(0.5)
        return probe.connect_ex(("127.0.0.1", port)) == 0


def open_when_ready(url: str, timeout: float = 120) -> None:
    """Open the page only once it answers, so the browser never shows an error."""
    def wait():
        deadline = time.time() + timeout
        while time.time() < deadline:
            try:
                urllib.request.urlopen(url, timeout=2)
                webbrowser.open(url)
                return
            except OSError:
                time.sleep(0.5)

    threading.Thread(target=wait, daemon=True).start()


def server(port: int) -> ThreadingHTTPServer:
    handler = functools.partial(_Handler, directory=str(ROOT / "web"))
    return ThreadingHTTPServer(("127.0.0.1", port), handler)


def _fmt(seconds):
    return "  --  " if seconds is None else f"{seconds * 1000:6.0f}"


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="equilibra", description="Compare load-balancing strategies.")
    p.add_argument("--version", action="version", version=__version__)
    sub = p.add_subparsers(dest="command", required=True)
    serve = sub.add_parser("serve", help="open the console in your browser")
    serve.add_argument("--port", type=int, default=8030)
    serve.add_argument("--no-browser", action="store_true", help="do not open a browser tab")
    compare = sub.add_parser("compare", help="every strategy on one scenario")
    compare.add_argument("scenario", choices=SCENARIOS)
    compare.add_argument("--seed", type=int, default=1)
    compare.add_argument("--load", type=float)
    bench = sub.add_parser("benchmark", help="every strategy, every scenario, many seeds")
    bench.add_argument("--seeds", type=int, default=20)
    bench.add_argument("--out", type=Path, default=ROOT / "eval" / "benchmark.json")
    args = p.parse_args(argv)

    try:
        if args.command == "serve":
            if port_in_use(args.port):
                raise ValueError(
                    f"port {args.port} is already in use (is another app still running?). "
                    f"Stop it, or pick another port: python -m equilibra serve --port {args.port + 1}")
            httpd = server(args.port)
            url = f"http://127.0.0.1:{args.port}/"
            print(f"Equilibra -> {url}  (Ctrl+C to stop)", flush=True)
            if not args.no_browser:
                open_when_ready(url)
            print("The page loads Python for the browser from a CDN, so it needs internet once.")
            try:
                httpd.serve_forever()
            except KeyboardInterrupt:
                pass
            return 0
        if args.command == "benchmark":
            from equilibra.benchmark import run

            results = run(args.seeds, log=lambda row: print(row, flush=True))
            args.out.parent.mkdir(parents=True, exist_ok=True)
            args.out.write_text(json.dumps(results, indent=1), encoding="utf-8")
            print(f"written to {args.out} after {results['seconds']} s")
            return 0

        reply = Session().handle({"cmd": "compare", "scenario": args.scenario, "seed": args.seed,
                                  "load": args.load})
        if not reply["ok"]:
            raise ValueError(reply["error"])
        print(f"{SCENARIOS[args.scenario].title}: {reply['requests']} requests, seed {args.seed}")
        print(f"{'strategy':<30}{'p50 ms':>8}{'p95 ms':>8}{'p99 ms':>8}{'dropped':>9}")
        for r in sorted(reply["results"], key=lambda r: r["p95"] or 1e9):
            print(f"{BALANCERS[r['balancer']].label:<30}{_fmt(r['p50']):>8}{_fmt(r['p95']):>8}"
                  f"{_fmt(r['p99']):>8}{r['drop_rate']:>9.1%}")
        return 0
    except (ValueError, OSError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
