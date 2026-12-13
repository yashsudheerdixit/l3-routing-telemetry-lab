"""Collects and parses FRR BGP summary and OSPF neighbor JSON telemetry."""

from __future__ import annotations

import argparse
import json
import re
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

from telemetry.runner import DEFAULT_CONTAINER_PREFIX, CommandRunner, docker_exec

DEFAULT_NODES = ("r1", "r2", "r3")
BGP_SUMMARY_CMD = ["vtysh", "-c", "show ip bgp summary json"]
OSPF_NEIGHBOR_CMD = ["vtysh", "-c", "show ip ospf neighbor json"]

_UPTIME_HMS_RE = re.compile(r"^(?:(\d+)d)?(?:(\d+)h)?(?:(\d+):)?(\d{1,2}):(\d{2})$")


@dataclass(frozen=True)
class BgpPeerStatus:
    """Parsed FRR eBGP neighbor summary for one peer."""

    node: str
    peer_ip: str
    remote_as: int
    state: str
    uptime_seconds: int
    prefixes_received: int
    messages_received: int = 0
    messages_sent: int = 0

    @property
    def is_established(self) -> bool:
        return self.state.lower() == "established"


@dataclass(frozen=True)
class OspfNeighborStatus:
    """Parsed FRR OSPF neighbor state entry."""

    node: str
    neighbor_id: str
    interface_name: str
    interface_address: str
    state: str
    priority: int = 1
    dead_time_msec: int = 0

    @property
    def is_full(self) -> bool:
        return self.state.lower().startswith("full")


@dataclass
class RouterTelemetrySnapshot:
    """BGP and OSPF telemetry snapshot for a single FRR router."""

    node: str
    local_as: int | None = None
    router_id: str | None = None
    bgp_peers: list[BgpPeerStatus] = field(default_factory=list)
    ospf_neighbors: list[OspfNeighborStatus] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "node": self.node,
            "local_as": self.local_as,
            "router_id": self.router_id,
            "bgp_peers": [asdict(p) | {"is_established": p.is_established} for p in self.bgp_peers],
            "ospf_neighbors": [asdict(n) | {"is_full": n.is_full} for n in self.ospf_neighbors],
            "errors": list(self.errors),
        }


@dataclass
class ClusterTelemetry:
    """Aggregated telemetry snapshot across all lab routers."""

    collected_at_utc: str
    routers: list[RouterTelemetrySnapshot] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "collected_at_utc": self.collected_at_utc,
            "routers": [r.to_dict() for r in self.routers],
        }


def _parse_uptime_seconds(peer_data: dict[str, Any]) -> int:
    msec = peer_data.get("peerUptimeMsec")
    if isinstance(msec, (int, float)) and msec >= 0:
        return int(msec // 1000)
    raw = str(peer_data.get("peerUptime") or "").strip()
    if not raw or raw.lower() == "never":
        return 0
    if raw.isdigit():
        return int(raw)
    match = _UPTIME_HMS_RE.match(raw)
    if not match:
        return 0
    days, hours, h_col, mins, secs = match.groups()
    total = int(secs) + int(mins) * 60
    if h_col is not None:
        total += int(h_col) * 3600
    if hours is not None:
        total += int(hours) * 3600
    if days is not None:
        total += int(days) * 86400
    return total


def _as_int(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def parse_bgp_summary(
    node: str,
    raw_json: str,
) -> tuple[int | None, str | None, list[BgpPeerStatus], list[str]]:
    """Parse `show ip bgp summary json` output into BgpPeerStatus records."""
    errors: list[str] = []
    try:
        payload = json.loads(raw_json)
    except json.JSONDecodeError as exc:
        return None, None, [], [f"{node}: invalid BGP summary JSON ({exc})"]

    if not isinstance(payload, dict):
        return None, None, [], [f"{node}: expected JSON object for BGP summary"]

    v4 = payload.get("ipv4Unicast") if "ipv4Unicast" in payload else payload
    if not isinstance(v4, dict):
        return None, None, [], [f"{node}: missing or invalid 'ipv4Unicast' section in BGP JSON"]

    local_as = _as_int(v4.get("as"), default=-1)
    router_id = str(v4.get("routerId")) if v4.get("routerId") else None
    peers_raw = v4.get("peers")
    if peers_raw is None:
        return (
            local_as if local_as > 0 else None,
            router_id,
            [],
            [f"{node}: missing 'peers' map in BGP summary JSON"],
        )
    if not isinstance(peers_raw, dict):
        return (
            local_as if local_as > 0 else None,
            router_id,
            [],
            [f"{node}: expected dict for BGP 'peers', got {type(peers_raw).__name__}"],
        )

    peers: list[BgpPeerStatus] = []
    for peer_ip, info in sorted(peers_raw.items()):
        if not isinstance(info, dict):
            errors.append(f"{node}: malformed peer entry for {peer_ip!r}")
            continue
        state = str(info.get("state") or "Unknown")
        pfx = info.get("pfxRcd")
        if pfx is None:
            pfx = info.get("prefixReceivedCount", 0)
        peers.append(
            BgpPeerStatus(
                node=node,
                peer_ip=str(peer_ip),
                remote_as=_as_int(info.get("remoteAs"), default=0),
                state=state,
                uptime_seconds=_parse_uptime_seconds(info),
                prefixes_received=_as_int(pfx, default=0),
                messages_received=_as_int(info.get("msgRcvd"), default=0),
                messages_sent=_as_int(info.get("msgSent"), default=0),
            )
        )

    return (local_as if local_as > 0 else None, router_id, peers, errors)


def parse_ospf_neighbors(
    node: str,
    raw_json: str,
) -> tuple[list[OspfNeighborStatus], list[str]]:
    """Parse `show ip ospf neighbor json` output into OspfNeighborStatus records."""
    errors: list[str] = []
    try:
        payload = json.loads(raw_json)
    except json.JSONDecodeError as exc:
        return [], [f"{node}: invalid OSPF neighbor JSON ({exc})"]

    if not isinstance(payload, dict):
        return [], [f"{node}: expected JSON object for OSPF neighbors"]

    raw_neighbors = payload.get("neighbors")
    if raw_neighbors is None:
        return [], [f"{node}: missing 'neighbors' map in OSPF JSON"]
    if not isinstance(raw_neighbors, dict):
        return [], [
            f"{node}: expected dict for OSPF 'neighbors', got {type(raw_neighbors).__name__}"
        ]

    neighbors: list[OspfNeighborStatus] = []
    for nbr_id, entries in sorted(raw_neighbors.items()):
        entry_list = entries if isinstance(entries, list) else [entries]
        for entry in entry_list:
            if not isinstance(entry, dict):
                errors.append(f"{node}: malformed OSPF neighbor entry for {nbr_id!r}")
                continue
            state = str(entry.get("nbrState") or entry.get("state") or "Unknown")
            neighbors.append(
                OspfNeighborStatus(
                    node=node,
                    neighbor_id=str(nbr_id),
                    interface_name=str(entry.get("ifaceName") or ""),
                    interface_address=str(entry.get("address") or ""),
                    state=state,
                    priority=_as_int(entry.get("priority"), default=1),
                    dead_time_msec=_as_int(entry.get("deadTimeMsec"), default=0),
                )
            )
    return neighbors, errors


def collect_node_telemetry(
    node: str,
    runner: CommandRunner | None = None,
    prefix: str = DEFAULT_CONTAINER_PREFIX,
) -> RouterTelemetrySnapshot:
    """Collect BGP summary and OSPF neighbor telemetry for one router node."""
    snap = RouterTelemetrySnapshot(node=node)

    bgp_res = docker_exec(node, BGP_SUMMARY_CMD, runner=runner, prefix=prefix)
    if bgp_res.returncode != 0:
        msg = bgp_res.stderr.strip() or f"exit code {bgp_res.returncode}"
        snap.errors.append(f"{node}: BGP telemetry command failed: {msg}")
    else:
        local_as, router_id, peers, parse_errs = parse_bgp_summary(node, bgp_res.stdout)
        snap.local_as = local_as
        snap.router_id = router_id
        snap.bgp_peers = peers
        snap.errors.extend(parse_errs)

    ospf_res = docker_exec(node, OSPF_NEIGHBOR_CMD, runner=runner, prefix=prefix)
    if ospf_res.returncode != 0:
        msg = ospf_res.stderr.strip() or f"exit code {ospf_res.returncode}"
        snap.errors.append(f"{node}: OSPF telemetry command failed: {msg}")
    else:
        neighbors, parse_errs = parse_ospf_neighbors(node, ospf_res.stdout)
        snap.ospf_neighbors = neighbors
        snap.errors.extend(parse_errs)

    return snap


def collect_cluster_telemetry(
    nodes: Iterable[str] = DEFAULT_NODES,
    runner: CommandRunner | None = None,
    prefix: str = DEFAULT_CONTAINER_PREFIX,
) -> ClusterTelemetry:
    """Collect telemetry snapshots across all specified router nodes."""
    snapshots = [collect_node_telemetry(node, runner=runner, prefix=prefix) for node in nodes]
    return ClusterTelemetry(
        collected_at_utc=datetime.now(timezone.utc).isoformat(),
        routers=snapshots,
    )


def load_cluster_from_dir(mock_dir: Path, nodes: Iterable[str] = DEFAULT_NODES) -> ClusterTelemetry:
    """Load saved `<node>_bgp.json` and `<node>_ospf.json` fixtures for offline inspection."""
    routers: list[RouterTelemetrySnapshot] = []
    for node in nodes:
        snap = RouterTelemetrySnapshot(node=node)
        bgp_file = mock_dir / f"{node}_bgp.json"
        ospf_file = mock_dir / f"{node}_ospf.json"
        if bgp_file.exists():
            local_as, router_id, peers, errs = parse_bgp_summary(
                node, bgp_file.read_text(encoding="utf-8")
            )
            snap.local_as = local_as
            snap.router_id = router_id
            snap.bgp_peers = peers
            snap.errors.extend(errs)
        else:
            snap.errors.append(f"{node}: missing {bgp_file}")
        if ospf_file.exists():
            neighbors, errs = parse_ospf_neighbors(node, ospf_file.read_text(encoding="utf-8"))
            snap.ospf_neighbors = neighbors
            snap.errors.extend(errs)
        else:
            snap.errors.append(f"{node}: missing {ospf_file}")
        routers.append(snap)
    return ClusterTelemetry(
        collected_at_utc=datetime.now(timezone.utc).isoformat(),
        routers=routers,
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Collect FRR OSPF/BGP telemetry JSON.")
    parser.add_argument("--nodes", nargs="+", default=list(DEFAULT_NODES))
    parser.add_argument("--prefix", default=DEFAULT_CONTAINER_PREFIX)
    parser.add_argument(
        "--mock-dir", type=Path, help="Read <node>_bgp.json / <node>_ospf.json offline"
    )
    parser.add_argument("--output", type=Path, default=Path("reports/telemetry_latest.json"))
    args = parser.parse_args(argv)

    cluster = (
        load_cluster_from_dir(args.mock_dir, nodes=args.nodes)
        if args.mock_dir
        else collect_cluster_telemetry(nodes=args.nodes, prefix=args.prefix)
    )
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(cluster.to_dict(), indent=2), encoding="utf-8")
    print(f"Saved cluster telemetry for {len(cluster.routers)} node(s) -> {args.output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
