"""Analyzes OSPF/BGP telemetry & failover convergence and exports JSON + Markdown reports."""

from __future__ import annotations

import argparse
import json
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from telemetry.collector import (
    DEFAULT_NODES,
    ClusterTelemetry,
    collect_cluster_telemetry,
    load_cluster_from_dir,
)
from telemetry.failover_bench import FailoverResult

DEFAULT_MAX_CONVERGENCE_MS = 2000.0


@dataclass(frozen=True)
class RoutingAnomaly:
    """Detected routing, telemetry, or convergence anomaly."""

    code: str
    severity: str
    node: str
    entity: str
    message: str


@dataclass
class AnalysisReport:
    """Full health report combining parsed telemetry, failover timing, and anomalies."""

    generated_at_utc: str
    healthy: bool
    summary: dict[str, Any]
    anomalies: list[RoutingAnomaly] = field(default_factory=list)
    telemetry: ClusterTelemetry | None = None
    failover: FailoverResult | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "generated_at_utc": self.generated_at_utc,
            "healthy": self.healthy,
            "summary": self.summary,
            "anomalies": [asdict(a) for a in self.anomalies],
            "telemetry": self.telemetry.to_dict() if self.telemetry else None,
            "failover": self.failover.to_dict() if self.failover else None,
        }


def analyze_telemetry(
    cluster: ClusterTelemetry,
    failover: FailoverResult | None = None,
    expected_bgp_peers: int = 2,
    expected_ospf_neighbors: int = 2,
    max_convergence_ms: float = DEFAULT_MAX_CONVERGENCE_MS,
) -> AnalysisReport:
    """Evaluate BGP sessions, OSPF adjacencies, prefix counts, and failover convergence."""
    anomalies: list[RoutingAnomaly] = []
    total_peers = 0
    established_peers = 0
    total_ospf = 0
    full_ospf = 0

    for snap in cluster.routers:
        for err in snap.errors:
            anomalies.append(
                RoutingAnomaly(
                    code="MALFORMED_TELEMETRY",
                    severity="CRITICAL",
                    node=snap.node,
                    entity="vtysh",
                    message=err,
                )
            )

        if not snap.errors and len(snap.bgp_peers) < expected_bgp_peers:
            anomalies.append(
                RoutingAnomaly(
                    code="MISSING_BGP_PEERS",
                    severity="HIGH",
                    node=snap.node,
                    entity="bgp",
                    message=(
                        f"Expected {expected_bgp_peers} BGP peers, found {len(snap.bgp_peers)}"
                    ),
                )
            )

        for peer in snap.bgp_peers:
            total_peers += 1
            if peer.is_established:
                established_peers += 1
                if peer.prefixes_received <= 0:
                    anomalies.append(
                        RoutingAnomaly(
                            code="BGP_MISSING_PREFIXES",
                            severity="HIGH",
                            node=snap.node,
                            entity=f"AS{peer.remote_as} ({peer.peer_ip})",
                            message=f"Established BGP peer {peer.peer_ip} received 0 prefixes",
                        )
                    )
            else:
                anomalies.append(
                    RoutingAnomaly(
                        code="BGP_PEER_DOWN",
                        severity="CRITICAL",
                        node=snap.node,
                        entity=f"AS{peer.remote_as} ({peer.peer_ip})",
                        message=f"BGP peer {peer.peer_ip} is in state '{peer.state}'",
                    )
                )

        if not snap.errors and len(snap.ospf_neighbors) < expected_ospf_neighbors:
            anomalies.append(
                RoutingAnomaly(
                    code="MISSING_OSPF_NEIGHBORS",
                    severity="HIGH",
                    node=snap.node,
                    entity="ospf",
                    message=(
                        f"Expected {expected_ospf_neighbors} OSPF neighbors, "
                        f"found {len(snap.ospf_neighbors)}"
                    ),
                )
            )

        for nbr in snap.ospf_neighbors:
            total_ospf += 1
            if nbr.is_full:
                full_ospf += 1
            else:
                anomalies.append(
                    RoutingAnomaly(
                        code="OSPF_NEIGHBOR_NOT_FULL",
                        severity="CRITICAL",
                        node=snap.node,
                        entity=f"{nbr.neighbor_id} ({nbr.interface_name})",
                        message=f"OSPF neighbor {nbr.neighbor_id} state is '{nbr.state}'",
                    )
                )

    if failover is not None:
        if not failover.converged:
            anomalies.append(
                RoutingAnomaly(
                    code="FAILOVER_TIMEOUT",
                    severity="CRITICAL",
                    node=failover.node,
                    entity=failover.target_prefix,
                    message=failover.error or "Failover did not reconverge",
                )
            )
        elif failover.convergence_ms is not None and failover.convergence_ms > max_convergence_ms:
            anomalies.append(
                RoutingAnomaly(
                    code="SLOW_CONVERGENCE",
                    severity="HIGH",
                    node=failover.node,
                    entity=failover.target_prefix,
                    message=(
                        f"Convergence took {failover.convergence_ms:.2f}ms "
                        f"(threshold <= {max_convergence_ms:.0f}ms)"
                    ),
                )
            )
        if not failover.link_restored:
            anomalies.append(
                RoutingAnomaly(
                    code="LINK_NOT_RESTORED",
                    severity="CRITICAL",
                    node=failover.node,
                    entity=failover.link_down_iface,
                    message=f"Failed to bring {failover.node}:{failover.link_down_iface} back up",
                )
            )

    summary = {
        "routers_checked": len(cluster.routers),
        "bgp_peers_established": f"{established_peers}/{total_peers}",
        "ospf_neighbors_full": f"{full_ospf}/{total_ospf}",
        "failover_converged": failover.converged if failover else None,
        "convergence_ms": failover.convergence_ms if failover else None,
        "anomaly_count": len(anomalies),
    }

    return AnalysisReport(
        generated_at_utc=datetime.now(timezone.utc).isoformat(),
        healthy=len(anomalies) == 0,
        summary=summary,
        anomalies=anomalies,
        telemetry=cluster,
        failover=failover,
    )


def render_markdown_report(report: AnalysisReport) -> str:
    """Format an AnalysisReport into a human-readable Markdown summary."""
    status = (
        "HEALTHY"
        if report.healthy
        else f"DEGRADED ({len(report.anomalies)} anomaly/anomalies)"
    )
    lines = [
        "# L3 Routing Telemetry & Convergence Report",
        "",
        f"- **Generated (UTC):** `{report.generated_at_utc}`",
        f"- **Status:** **{status}**",
        f"- **Routers Checked:** `{report.summary['routers_checked']}`",
        f"- **BGP Peers Established:** `{report.summary['bgp_peers_established']}`",
        f"- **OSPF Neighbors Full:** `{report.summary['ospf_neighbors_full']}`",
    ]
    if report.failover is not None:
        conv = (
            f"{report.failover.convergence_ms} ms"
            if report.failover.converged
            else f"FAILED ({report.failover.error})"
        )
        lines.append(
            f"- **Failover Benchmark "
            f"(`{report.failover.node}:{report.failover.link_down_iface}` -> "
            f"`{report.failover.target_prefix}`):** `{conv}`"
        )

    lines.extend(["", "## Detected Anomalies", ""])
    if not report.anomalies:
        lines.append("_None — all BGP peers Established with prefixes and OSPF neighbors Full._")
    else:
        lines.append("| Severity | Code | Node | Entity | Details |")
        lines.append("| --- | --- | --- | --- | --- |")
        for a in report.anomalies:
            lines.append(f"| {a.severity} | `{a.code}` | `{a.node}` | `{a.entity}` | {a.message} |")

    if report.telemetry and report.telemetry.routers:
        lines.extend(["", "## Per-Router BGP Summary", ""])
        lines.append("| Router | Local AS | Peer IP | Remote AS | State | Uptime (s) | Prefixes |")
        lines.append("| --- | --- | --- | --- | --- | --- | --- |")
        for snap in report.telemetry.routers:
            for p in snap.bgp_peers:
                lines.append(
                    f"| `{snap.node}` | {snap.local_as or '-'} | `{p.peer_ip}` | "
                    f"AS{p.remote_as} | `{p.state}` | {p.uptime_seconds} | {p.prefixes_received} |"
                )

    lines.append("")
    return "\n".join(lines)


def export_report(
    report: AnalysisReport,
    out_dir: Path | str = Path("reports"),
) -> tuple[Path, Path]:
    """Write `telemetry_report.json` and `telemetry_report.md` into `out_dir`."""
    target = Path(out_dir)
    target.mkdir(parents=True, exist_ok=True)
    json_path = target / "telemetry_report.json"
    md_path = target / "telemetry_report.md"
    json_path.write_text(json.dumps(report.to_dict(), indent=2), encoding="utf-8")
    md_path.write_text(render_markdown_report(report), encoding="utf-8")
    return json_path, md_path


def _load_failover_json(path: Path | None) -> FailoverResult | None:
    if path is None or not path.exists():
        return None
    data = json.loads(path.read_text(encoding="utf-8"))
    return FailoverResult(**data)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Analyze FRR telemetry and export JSON + MD reports."
    )
    parser.add_argument("--nodes", nargs="+", default=list(DEFAULT_NODES))
    parser.add_argument(
        "--mock-dir", type=Path, help="Read <node>_bgp.json / <node>_ospf.json offline"
    )
    parser.add_argument(
        "--failover-json", type=Path, help="Optional failover_latest.json to evaluate"
    )
    parser.add_argument("--max-convergence-ms", type=float, default=DEFAULT_MAX_CONVERGENCE_MS)
    parser.add_argument("--output-dir", type=Path, default=Path("reports"))
    args = parser.parse_args(argv)

    cluster = (
        load_cluster_from_dir(args.mock_dir, nodes=args.nodes)
        if args.mock_dir
        else collect_cluster_telemetry(nodes=args.nodes)
    )
    failover = _load_failover_json(args.failover_json)
    report = analyze_telemetry(
        cluster,
        failover=failover,
        max_convergence_ms=args.max_convergence_ms,
    )
    json_path, md_path = export_report(report, out_dir=args.output_dir)
    print(f"Healthy={report.healthy} | Anomalies={len(report.anomalies)}")
    print(f"Exported: {json_path} and {md_path}")
    return 0 if report.healthy else 1


if __name__ == "__main__":
    raise SystemExit(main())
