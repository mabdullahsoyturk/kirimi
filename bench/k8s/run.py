"""End-to-end benchmark: a FastAPI service with MongoDB in Kubernetes (kind).

    python bench/k8s/run.py up        # cluster, images, MongoDB, the app
    python bench/k8s/run.py bench     # measure; see --help for the options
    python bench/k8s/run.py down      # delete the cluster

Requires docker, kind and kubectl; the script itself uses only the standard
library. See README.md for what is measured and why.
"""

import argparse
import json
import shutil
import subprocess
import sys
import time
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
CLUSTER = "kirimi-bench"
CONTEXT = f"kind-{CLUSTER}"
APP_IMAGE = "kirimi-bench-app:dev"
LOADGEN_IMAGE = "kirimi-bench-loadgen:dev"
MONGO_IMAGE = "mongo:8.0.38"
PARSERS = ["python-multipart", "kirimi", "kirimi-streaming"]  # app variants
# Host CPUs of each kind node (docker --cpuset-cpus). The defaults suit a
# 16-thread Intel 12th gen laptop: P-cores 0-7 (two threads each), E-cores
# 8-15. The app node gets two P-cores for its two 1-CPU pods.
DEFAULT_CPUSETS = "control-plane=0-1,app=2-5,db=6-7,loadgen=8-15"


def run(*args: str, capture: bool = False, check: bool = True, quiet: bool = False) -> str:
    if not quiet:
        print("+", " ".join(args), flush=True)
    result = subprocess.run(args, check=check, text=True, capture_output=capture)
    return result.stdout if capture else ""


def kubectl(*args: str, capture: bool = True, check: bool = True) -> str:
    return run("kubectl", "--context", CONTEXT, *args, capture=capture, check=check, quiet=True)


def node(role: str) -> str:
    return kubectl(
        "get", "nodes", "-l", f"bench/role={role}", "-o", "jsonpath={.items[0].metadata.name}"
    )


def pin_nodes(cpusets: str) -> None:
    for item in cpusets.split(","):
        role, cpus = item.split("=")
        name = f"{CLUSTER}-control-plane" if role == "control-plane" else node(role)
        run("docker", "update", "--cpuset-cpus", cpus, name, capture=True)


def shape_nodes(rtt_ms: float, jitter_ms: float, db_rtt_ms: float) -> None:
    """Delay the traffic that leaves the load generator's and MongoDB's nodes.

    Only one direction is delayed, so the round-trip time is the delay. The
    default netem queue (1000 packets) would drop packets at high rates.
    """
    for role, delay, jitter in (("loadgen", rtt_ms, jitter_ms), ("db", db_rtt_ms, 0)):
        cmd = ["tc", "qdisc", "replace", "dev", "eth0", "root", "netem", "limit", "100000"]
        if delay > 0:
            cmd += ["delay", f"{delay}ms"]
            if jitter > 0:
                cmd += [f"{jitter}ms", "distribution", "normal"]
        run("docker", "exec", node(role), *cmd)


def up(args: argparse.Namespace) -> None:
    for tool in ("docker", "kind", "kubectl"):
        if not shutil.which(tool):
            sys.exit(f"{tool} is required")
    clusters = run("kind", "get", "clusters", capture=True).split()
    if CLUSTER not in clusters:
        run("kind", "create", "cluster", "--config", str(HERE / "kind.yaml"))
    if args.cpusets:
        pin_nodes(args.cpusets)
    run("docker", "build", "-f", str(HERE / "app" / "Dockerfile"), "-t", APP_IMAGE, str(REPO))
    run("docker", "build", "-t", LOADGEN_IMAGE, str(HERE / "loadgen"))
    run("docker", "pull", "-q", MONGO_IMAGE)
    run("kind", "load", "docker-image", "--name", CLUSTER, APP_IMAGE, LOADGEN_IMAGE, MONGO_IMAGE)
    kubectl("apply", "-f", str(HERE / "manifests" / "mongo.yaml"), capture=False)
    kubectl("rollout", "status", "statefulset/mongo", "--timeout=300s", capture=False)
    kubectl("apply", "-f", str(HERE / "manifests" / "app.yaml"), capture=False)
    # Picks up a rebuilt image after `up` ran before.
    for parser in PARSERS:
        kubectl("rollout", "restart", f"deployment/app-{parser}", capture=False)
    for parser in PARSERS:
        kubectl("rollout", "status", f"deployment/app-{parser}", "--timeout=300s", capture=False)
    print("Ready. Run: python bench/k8s/run.py bench")


def down(args: argparse.Namespace) -> None:
    run("kind", "delete", "cluster", "--name", CLUSTER)


def pods(selector: str) -> list[str]:
    out = kubectl(
        "get", "pods", "-l", selector, "--field-selector=status.phase=Running", "-o", "name"
    )
    return out.split()


def cpu_stat(pod_names: list[str], container: str) -> dict[str, float]:
    """Sum of the containers' cgroup CPU counters, in seconds."""
    total = {"usage": 0.0, "throttled": 0.0, "periods": 0.0, "nr_throttled": 0.0}
    for pod in pod_names:
        out = kubectl("exec", pod, "-c", container, "--", "cat", "/sys/fs/cgroup/cpu.stat")
        stat = dict(line.split() for line in out.splitlines())
        total["usage"] += int(stat["usage_usec"]) / 1e6
        total["throttled"] += int(stat.get("throttled_usec", 0)) / 1e6
        total["periods"] += int(stat.get("nr_periods", 0))
        total["nr_throttled"] += int(stat.get("nr_throttled", 0))
    return total


RESET_DB = """
const b = db.getSiblingDB('bench');
b.fs.files.drop(); b.fs.chunks.drop();
b.fs.chunks.createIndex({files_id: 1, n: 1}, {unique: true});
b.fs.files.createIndex({filename: 1, uploadDate: 1});
b.comments.deleteMany({});
b.documents.deleteMany({seed: {$ne: true}});
b.documents.updateMany({}, {$set: {comment_count: 0}});
b.users.updateMany({}, {$unset: {avatar: '', bio: '', location: '', website: '', updated_at: ''}});
"""


def reset_db() -> None:
    kubectl("exec", "mongo-0", "--", "mongosh", "--quiet", "--eval", RESET_DB)


def k6_job(
    name: str, target: str, rate: int, duration: int, args: argparse.Namespace, **extra: str
) -> dict[str, Any]:
    env = {
        "TARGET": target,
        "RATE": str(rate),
        "DURATION": f"{duration}s",
        "MIX": args.mix,
        **extra,
    }
    init = []
    if args.uplink:
        # Per-connection upload rate: fq paces each TCP flow separately.
        init.append(
            {
                "name": "shape",
                "image": LOADGEN_IMAGE,
                "imagePullPolicy": "Never",
                "command": [
                    "tc",
                    "qdisc",
                    "replace",
                    "dev",
                    "eth0",
                    "root",
                    "fq",
                    "maxrate",
                    args.uplink,
                ],
                "securityContext": {"runAsUser": 0, "capabilities": {"add": ["NET_ADMIN"]}},
            }
        )
    return {
        "apiVersion": "batch/v1",
        "kind": "Job",
        "metadata": {"name": name, "labels": {"app": "k6"}},
        "spec": {
            "backoffLimit": 0,
            "template": {
                "metadata": {"labels": {"app": "k6"}},
                "spec": {
                    "restartPolicy": "Never",
                    "nodeSelector": {"bench/role": "loadgen"},
                    "initContainers": init,
                    "containers": [
                        {
                            "name": "k6",
                            "image": LOADGEN_IMAGE,
                            "imagePullPolicy": "Never",
                            "args": ["run", "--quiet", "--no-color", "/script.js"],
                            "env": [{"name": k, "value": v} for k, v in env.items()],
                            "resources": {"requests": {"cpu": "2", "memory": "1Gi"}},
                        }
                    ],
                },
            },
        },
    }


def run_k6(
    name: str, target: str, rate: int, duration: int, args: argparse.Namespace, **extra: str
) -> dict[str, Any]:
    kubectl("delete", "job", name, "--ignore-not-found", "--wait=true")
    manifest = json.dumps(k6_job(name, target, rate, duration, args, **extra))
    subprocess.run(
        ["kubectl", "--context", CONTEXT, "apply", "-f", "-"],
        input=manifest,
        text=True,
        check=True,
        capture_output=True,
    )
    deadline = time.monotonic() + duration + 300
    while True:
        status = json.loads(kubectl("get", "job", name, "-o", "json"))["status"]
        if status.get("succeeded") or status.get("failed"):
            break
        if time.monotonic() > deadline:
            sys.exit(f"k6 job {name} did not finish")
        time.sleep(2)
    logs = kubectl("logs", f"job/{name}", "-c", "k6")
    kubectl("delete", "job", name, "--wait=false")
    for line in logs.splitlines():
        if line.startswith("@@SUMMARY@@"):
            return json.loads(line.removeprefix("@@SUMMARY@@"))
    sys.exit(f"k6 job {name} failed:\n{logs}")


def metric(summary: dict[str, Any], name: str) -> dict[str, float]:
    return summary["metrics"].get(name, {}).get("values", {})


def measure(parser: str, rate: int, duration: int, args: argparse.Namespace) -> dict[str, Any]:
    app_pods = pods(f"app=app-{parser}")
    reset_db()
    before_app, before_db = cpu_stat(app_pods, "app"), cpu_stat(["mongo-0"], "mongo")
    started = time.monotonic()
    name = f"k6-{parser}-{rate}"
    summary = run_k6(name, f"http://app-{parser}:8000", rate, duration, args)
    elapsed = time.monotonic() - started
    after_app, after_db = cpu_stat(app_pods, "app"), cpu_stat(["mongo-0"], "mongo")
    requests = metric(summary, "http_reqs").get("count", 0)
    app = {k: after_app[k] - before_app[k] for k in after_app}
    db = {k: after_db[k] - before_db[k] for k in after_db}
    result = {
        "parser": parser,
        "rate": rate,
        "duration": duration,
        "requests": requests,
        "achieved_rps": requests / duration,
        "dropped": metric(summary, "dropped_iterations").get("count", 0),
        "failed": metric(summary, "http_req_failed").get("rate", 0),
        "app_cpu_s": app["usage"],
        "app_throttled_s": app["throttled"],
        "app_throttled_periods": app["nr_throttled"] / app["periods"] if app["periods"] else 0,
        "db_cpu_s": db["usage"],
        "elapsed_s": elapsed,
        "summary": summary,
    }
    print(
        f"  {parser:<17} rate {rate:4}/s: {requests:7.0f} requests, "
        f"{result['failed'] * 100:5.2f}% failed, {result['dropped']:5.0f} dropped, "
        f"app {app['usage'] * 1000 / max(requests, 1):6.2f} CPU-ms/req, "
        f"p99 {metric(summary, 'http_req_duration').get('p(99)', 0):8.1f} ms",
        flush=True,
    )
    return result


def bench(args: argparse.Namespace) -> None:
    rates = [int(r) for r in args.rates.split(",")]
    parsers = args.parsers.split(",")
    out = (
        Path(args.out) if args.out else HERE / "results" / datetime.now().strftime("%Y-%m-%dT%H%M")
    )
    out.mkdir(parents=True, exist_ok=True)
    shape_nodes(args.rtt, args.jitter, args.db_rtt)
    # Reads only, at a low rate, each on a new connection: the TCP connect
    # time is then one client round-trip time.
    probe = run_k6(
        "k6-rtt-probe",
        f"http://app-{parsers[0]}:8000",
        5,
        10,
        args,
        MIX='{"read": 1}',
        NO_REUSE="1",
    )
    measured_rtt = metric(probe, "http_req_connecting").get("med", 0)
    setup = {
        "date": datetime.now().isoformat(timespec="seconds"),
        "measured_client_rtt_ms": measured_rtt,
        "repository": run(
            "git", "-C", str(REPO), "describe", "--always", "--dirty", capture=True, quiet=True
        ).strip(),
        "rates": rates,
        "parsers": parsers,
        "duration_s": args.duration,
        "rounds": args.rounds,
        "mix": json.loads(args.mix),
        "client_rtt_ms": args.rtt,
        "client_jitter_ms": args.jitter,
        "client_uplink": args.uplink,
        "db_rtt_ms": args.db_rtt,
        "cpusets": {
            n: run(
                "docker", "inspect", "-f", "{{.HostConfig.CpusetCpus}}", n, capture=True, quiet=True
            ).strip()
            for n in run(
                "kind", "get", "nodes", "--name", CLUSTER, capture=True, quiet=True
            ).split()
        },
        "nodes": {role: node(role) for role in ("app", "db", "loadgen")},
    }
    (out / "setup.json").write_text(json.dumps(setup, indent=2))
    print(f"== Writing results to {out}")

    results: list[dict[str, Any]] = []
    if args.warmup:
        print("== Warming up")
        for parser in parsers:
            measure(parser, rates[0], args.warmup, args)
    for round_ in range(args.rounds):
        print(f"== Round {round_ + 1}/{args.rounds}")
        for rate in rates:
            # Alternate the order, so that drift affects both parsers alike.
            order = parsers if (round_ + rates.index(rate)) % 2 == 0 else parsers[::-1]
            for parser in order:
                result = measure(parser, rate, args.duration, args)
                result["round"] = round_
                results.append(result)
                (out / "results.json").write_text(json.dumps(results, indent=1))
    report = render(setup, results)
    (out / "report.md").write_text(report)
    print(report)
    print(f"Results: {out}")


def render(setup: dict[str, Any], results: list[dict[str, Any]]) -> str:
    """Markdown report: one row per parser and rate (medians over rounds)."""
    from statistics import median

    kinds = list(setup["mix"])
    lines = [
        "# FastAPI + MongoDB on Kubernetes",
        "",
        f"- Date: {setup['date']}, repository {setup['repository']}",
        f"- Mix: {', '.join(f'{k} {v}' for k, v in setup['mix'].items())}; "
        f"{setup['duration_s']} s per rate, {setup['rounds']} round(s), medians over rounds",
        f"- Client: RTT {setup['client_rtt_ms']} ms (jitter {setup['client_jitter_ms']} ms), "
        f"uplink {setup['client_uplink'] or 'unlimited'} per connection; MongoDB RTT {setup['db_rtt_ms']} ms",
        "- App: 2 pods × 1 CPU (CFS limit), uvicorn + uvloop + httptools, 1 process per pod",
        "",
    ]

    Row = dict[str, Any]

    def agg(rows: list[Row], key: Callable[[Row], float]) -> float:
        return median(key(r) for r in rows)

    def dur(
        kind: str | None, stat: str, metric_name: str = "http_req_duration"
    ) -> Callable[[Row], float]:
        name = metric_name if kind is None else f"{metric_name}{{kind:{kind}}}"
        return lambda r: metric(r["summary"], name).get(stat, float("nan"))

    lines += [
        "## Throughput and CPU",
        "",
        "| Rate (req/s) | Parser | Achieved | Failed | Dropped | App CPU (ms/req) | App CPU (cores) | Throttled periods | MongoDB CPU (ms/req) | p50 (ms) | p99 (ms) |",
        "|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    groups: dict[tuple[int, str], list[dict[str, Any]]] = {}
    for r in results:
        groups.setdefault((r["rate"], r["parser"]), []).append(r)
    for (rate, parser), rows in sorted(
        groups.items(), key=lambda g: (g[0][0], setup["parsers"].index(g[0][1]))
    ):
        lines.append(
            f"| {rate} | {parser} | {agg(rows, lambda r: r['achieved_rps']):.1f} "
            f"| {agg(rows, lambda r: r['failed']) * 100:.2f}% | {agg(rows, lambda r: r['dropped']):.0f} "
            f"| {agg(rows, lambda r: r['app_cpu_s'] * 1000 / max(r['requests'], 1)):.2f} "
            f"| {agg(rows, lambda r: r['app_cpu_s'] / r['duration']):.2f} "
            f"| {agg(rows, lambda r: r['app_throttled_periods']) * 100:.1f}% "
            f"| {agg(rows, lambda r: r['db_cpu_s'] * 1000 / max(r['requests'], 1)):.2f} "
            f"| {agg(rows, dur(None, 'med')):.1f} | {agg(rows, dur(None, 'p(99)')):.1f} |"
        )
    lines += [
        "",
        "## Latency by request type",
        "",
        "Total time (sending the body included) and time to first byte after the",
        "body was sent (`waiting`), in ms.",
        "",
        "| Rate | Parser | "
        + " | ".join(f"{k} p50 | {k} p99 | {k} wait p99" for k in kinds)
        + " |",
        "|---:|---|" + "---:|---:|---:|" * len(kinds),
    ]
    for (rate, parser), rows in sorted(
        groups.items(), key=lambda g: (g[0][0], setup["parsers"].index(g[0][1]))
    ):
        cells = []
        for k in kinds:
            cells += [
                f"{agg(rows, dur(k, 'med')):.1f}",
                f"{agg(rows, dur(k, 'p(99)')):.1f}",
                f"{agg(rows, dur(k, 'p(99)', 'http_req_waiting')):.1f}",
            ]
        lines.append(f"| {rate} | {parser} | " + " | ".join(cells) + " |")

    # Checks that the network shaping works: TCP connect time is one RTT,
    # body size / sending time is the upload rate.
    lines += ["", "## Network checks", ""]
    lines.append(
        f"- TCP connect time at 5 req/s, new connection per request (= client RTT): "
        f"{setup['measured_client_rtt_ms']:.1f} ms (set: {setup['client_rtt_ms']} ms)"
    )
    lines.append("")
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    p_up = sub.add_parser("up", help="create the cluster and deploy")
    p_up.add_argument(
        "--cpusets",
        default=DEFAULT_CPUSETS,
        help=f"host CPUs per node, or '' to not pin (default: {DEFAULT_CPUSETS})",
    )
    sub.add_parser("down", help="delete the cluster")
    p_bench = sub.add_parser("bench", help="run the benchmark")
    p_bench.add_argument(
        "--rates", default="500,800", help="request rates (req/s), comma-separated"
    )
    p_bench.add_argument("--duration", type=int, default=35, help="seconds per rate")
    p_bench.add_argument(
        "--warmup", type=int, default=10, help="warm-up seconds per parser (0: none)"
    )
    p_bench.add_argument(
        "--rounds", type=int, default=2, help="repetitions; the report shows medians"
    )
    p_bench.add_argument("--parsers", default=",".join(PARSERS))
    p_bench.add_argument(
        "--mix",
        default='{"read": 40, "comment": 35, "profile": 15, "document": 10}',
        help="request mix weights (JSON)",
    )
    p_bench.add_argument("--rtt", type=float, default=50, help="client round-trip time (ms)")
    p_bench.add_argument(
        "--jitter", type=float, default=0, help="client RTT jitter (ms); reorders packets"
    )
    p_bench.add_argument(
        "--uplink", default="20mbit", help="upload rate per connection ('' for unlimited)"
    )
    p_bench.add_argument("--db-rtt", type=float, default=1, help="app-MongoDB round-trip time (ms)")
    p_bench.add_argument("--out", help="result directory (default: results/<timestamp>)")
    args = parser.parse_args()
    {"up": up, "down": down, "bench": bench}[args.command](args)


if __name__ == "__main__":
    main()
