"""Link-flap convergence benchmarker for the 3-router OSPF/eBGP triangle."""

from __future__ import annotations

import argparse
import json
import time
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from telemetry.collector import collect_cluster_telemetry
from telemetry.runner import DEFAULT_CONTAINER_PREFIX, CommandRunner, docker_exec

ROUTE_JSON_CMD = ["vtysh", "-c", "show ip route json"]


@dataclass(frozen=True)
class FailoverResult:
    """Measured control-plane convergence outcome after taking down a primary link."""

    node: str
    link_down_iface: str
    target_prefix: str
    expected_failover_via: str
    initial_nexthop: str | None
    failover_nexthop: str | None
    failover_iface: str | None
    converged: bool
    convergence_ms: float | None
    polls: int
    link_restored: bool
    timestamp_utc: str
    error: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def extract_route_nexthops(
    raw_json: str,
    target_prefix: str = "2.2.2.2/32",
) -> list[tuple[str, str, bool]]:
    """Extract `(nexthop_ip, interface_name, is_selected)` tuples for a target prefix."""
    try:
        payload = json.loads(raw_json)
    except json.JSONDecodeError:
        return []
    if not isinstance(payload, dict):
        return []

    routes = payload.get(target_prefix)
    if not isinstance(routes, list):
        return []

    found: list[tuple[str, str, bool]] = []
    for route in routes:
        if not isinstance(route, dict):
            continue
        selected = bool(route.get("selected", True))
        for nh in route.get("nexthops") or []:
            if not isinstance(nh, dict):
                continue
            ip = str(nh.get("ip") or "")
            iface = str(nh.get("interfaceName") or "")
            active = bool(nh.get("active", True)) and selected
            if ip or iface:
                found.append((ip, iface, active))
    return found


def _route_label(nexthops: list[tuple[str, str, bool]]) -> str | None:
    active = [n for n in nexthops if n[2]] or nexthops
    if not active:
        return None
    ip, iface, _ = active[0]
    return f"{ip} ({iface})".strip() if iface else ip


def _converged_via_backup(
    nexthops: list[tuple[str, str, bool]],
    expected_via_ip: str,
    expected_via_iface: str,
) -> tuple[bool, str | None, str | None]:
    for ip, iface, active in nexthops:
        if not active:
            continue
        if (expected_via_ip and ip == expected_via_ip) or (
            expected_via_iface and iface == expected_via_iface
        ):
            return True, ip or None, iface or None
    return False, None, None


def run_failover_benchmark(
    node: str = "r1",
    iface: str = "eth1",
    target_prefix: str = "2.2.2.2/32",
    expected_via_ip: str = "10.0.13.1",
    expected_via_iface: str = "eth2",
    poll_interval_ms: float = 100.0,
    timeout_ms: float = 10000.0,
    runner: CommandRunner | None = None,
    prefix: str = DEFAULT_CONTAINER_PREFIX,
    clock: Callable[[], float] = time.monotonic,
    sleeper: Callable[[float], None] = time.sleep,
    wait_restore_seconds: float = 0.0,
) -> FailoverResult:
    """Take `node:iface` down, poll `show ip route json` until backup converges, then restore."""
    ts = datetime.now(timezone.utc).isoformat()
    base_res = docker_exec(node, ROUTE_JSON_CMD, runner=runner, prefix=prefix)
    if base_res.returncode != 0:
        return FailoverResult(
            node=node,
            link_down_iface=iface,
            target_prefix=target_prefix,
            expected_failover_via=f"{expected_via_ip} ({expected_via_iface})",
            initial_nexthop=None,
            failover_nexthop=None,
            failover_iface=None,
            converged=False,
            convergence_ms=None,
            polls=0,
            link_restored=True,
            timestamp_utc=ts,
            error=base_res.stderr.strip() or f"baseline route check failed ({base_res.returncode})",
        )

    initial_nh = _route_label(extract_route_nexthops(base_res.stdout, target_prefix))
    down_res = docker_exec(node, ["ip", "link", "set", iface, "down"], runner=runner, prefix=prefix)
    if down_res.returncode != 0:
        return FailoverResult(
            node=node,
            link_down_iface=iface,
            target_prefix=target_prefix,
            expected_failover_via=f"{expected_via_ip} ({expected_via_iface})",
            initial_nexthop=initial_nh,
            failover_nexthop=None,
            failover_iface=None,
            converged=False,
            convergence_ms=None,
            polls=0,
            link_restored=True,
            timestamp_utc=ts,
            error=down_res.stderr.strip() or f"ip link set {iface} down failed",
        )

    start = clock()
    deadline = start + (timeout_ms / 1000.0)
    polls = 0
    converged = False
    failover_ip: str | None = None
    failover_if: str | None = None
    convergence_ms: float | None = None
    err: str | None = None

    try:
        while clock() <= deadline:
            polls += 1
            route_res = docker_exec(node, ROUTE_JSON_CMD, runner=runner, prefix=prefix)
            if route_res.returncode == 0:
                nhs = extract_route_nexthops(route_res.stdout, target_prefix)
                ok, hit_ip, hit_if = _converged_via_backup(
                    nhs, expected_via_ip, expected_via_iface
                )
                if ok:
                    converged = True
                    failover_ip = hit_ip
                    failover_if = hit_if
                    convergence_ms = round((clock() - start) * 1000.0, 2)
                    break
            sleeper(poll_interval_ms / 1000.0)
        if not converged:
            err = (
                f"Route {target_prefix} did not reconverge via "
                f"{expected_via_ip} within {timeout_ms:.0f}ms"
            )
    finally:
        up_res = docker_exec(node, ["ip", "link", "set", iface, "up"], runner=runner, prefix=prefix)
        link_restored = up_res.returncode == 0
        if not link_restored:
            restore_err = f"Failed to restore {node}:{iface}: {up_res.stderr.strip()}"
            err = f"{err}; {restore_err}" if err else restore_err
        elif wait_restore_seconds > 0:
            _wait_for_cluster_recovery(
                wait_seconds=wait_restore_seconds,
                runner=runner,
                prefix=prefix,
                clock=clock,
                sleeper=sleeper,
            )

    return FailoverResult(
        node=node,
        link_down_iface=iface,
        target_prefix=target_prefix,
        expected_failover_via=f"{expected_via_ip} ({expected_via_iface})",
        initial_nexthop=initial_nh,
        failover_nexthop=failover_ip,
        failover_iface=failover_if,
        converged=converged,
        convergence_ms=convergence_ms,
        polls=polls,
        link_restored=link_restored,
        timestamp_utc=ts,
        error=err,
    )


def _wait_for_cluster_recovery(
    wait_seconds: float,
    runner: CommandRunner | None,
    prefix: str,
    clock: Callable[[], float],
    sleeper: Callable[[float], None],
) -> bool:
    """Poll until BGP sessions with prefixes and Full OSPF neighbors re-establish."""
    deadline = clock() + wait_seconds
    while clock() <= deadline:
        cluster = collect_cluster_telemetry(runner=runner, prefix=prefix)
        all_healthy = bool(cluster.routers) and all(
            not snap.errors
            and len(snap.bgp_peers) >= 2
            and all(p.is_established and p.prefixes_received > 0 for p in snap.bgp_peers)
            and len(snap.ospf_neighbors) >= 2
            and all(n.is_full for n in snap.ospf_neighbors)
            for snap in cluster.routers
        )
        if all_healthy:
            return True
        sleeper(0.5)
    return False


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Benchmark OSPF/BGP failover convergence.")
    parser.add_argument("--node", default="r1")
    parser.add_argument("--iface", default="eth1")
    parser.add_argument("--prefix", default="2.2.2.2/32")
    parser.add_argument("--via-ip", default="10.0.13.1")
    parser.add_argument("--via-iface", default="eth2")
    parser.add_argument("--container-prefix", default=DEFAULT_CONTAINER_PREFIX)
    parser.add_argument("--poll-ms", type=float, default=100.0)
    parser.add_argument("--timeout-ms", type=float, default=10000.0)
    parser.add_argument("--wait-restore", type=float, default=0.0)
    parser.add_argument("--output", type=Path, default=Path("reports/failover_latest.json"))
    args = parser.parse_args(argv)

    result = run_failover_benchmark(
        node=args.node,
        iface=args.iface,
        target_prefix=args.prefix,
        expected_via_ip=args.via_ip,
        expected_via_iface=args.via_iface,
        poll_interval_ms=args.poll_ms,
        timeout_ms=args.timeout_ms,
        prefix=args.container_prefix,
        wait_restore_seconds=args.wait_restore,
    )
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result.to_dict(), indent=2), encoding="utf-8")
    status = f"{result.convergence_ms}ms" if result.converged else f"FAILED ({result.error})"
    print(
        f"Failover benchmark ({result.node}:{result.link_down_iface} "
        f"-> {result.target_prefix}): {status}"
    )
    return 0 if result.converged and result.link_restored else 1


if __name__ == "__main__":
    raise SystemExit(main())
