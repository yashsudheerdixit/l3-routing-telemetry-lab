"""L3 OSPF/eBGP routing telemetry, failover benchmarking, and anomaly analysis."""

from telemetry.analyzer import AnalysisReport, RoutingAnomaly, analyze_telemetry, export_report
from telemetry.collector import (
    BgpPeerStatus,
    ClusterTelemetry,
    OspfNeighborStatus,
    RouterTelemetrySnapshot,
    collect_cluster_telemetry,
    collect_node_telemetry,
)
from telemetry.failover_bench import FailoverResult, run_failover_benchmark

__all__ = [
    "AnalysisReport",
    "BgpPeerStatus",
    "ClusterTelemetry",
    "FailoverResult",
    "OspfNeighborStatus",
    "RouterTelemetrySnapshot",
    "RoutingAnomaly",
    "analyze_telemetry",
    "collect_cluster_telemetry",
    "collect_node_telemetry",
    "export_report",
    "run_failover_benchmark",
]
