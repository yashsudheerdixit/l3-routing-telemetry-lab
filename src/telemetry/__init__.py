"""L3 OSPF/eBGP routing telemetry, failover benchmarking, and anomaly analysis."""

from __future__ import annotations

from importlib import import_module
from typing import Any

_EXPORTS = {
    "AnalysisReport": ("telemetry.analyzer", "AnalysisReport"),
    "RoutingAnomaly": ("telemetry.analyzer", "RoutingAnomaly"),
    "analyze_telemetry": ("telemetry.analyzer", "analyze_telemetry"),
    "export_report": ("telemetry.analyzer", "export_report"),
    "BgpPeerStatus": ("telemetry.collector", "BgpPeerStatus"),
    "ClusterTelemetry": ("telemetry.collector", "ClusterTelemetry"),
    "OspfNeighborStatus": ("telemetry.collector", "OspfNeighborStatus"),
    "RouterTelemetrySnapshot": ("telemetry.collector", "RouterTelemetrySnapshot"),
    "collect_cluster_telemetry": ("telemetry.collector", "collect_cluster_telemetry"),
    "collect_node_telemetry": ("telemetry.collector", "collect_node_telemetry"),
    "FailoverResult": ("telemetry.failover_bench", "FailoverResult"),
    "run_failover_benchmark": ("telemetry.failover_bench", "run_failover_benchmark"),
}

__all__ = list(_EXPORTS)


def __getattr__(name: str) -> Any:
    if name not in _EXPORTS:
        raise AttributeError(f"module 'telemetry' has no attribute {name!r}")
    mod_name, attr_name = _EXPORTS[name]
    return getattr(import_module(mod_name), attr_name)
