"""Tests for anomaly detection and JSON/Markdown report export."""

from __future__ import annotations

import json
from pathlib import Path

from telemetry.analyzer import analyze_telemetry, export_report
from telemetry.analyzer import main as analyzer_main
from telemetry.collector import collect_cluster_telemetry
from telemetry.failover_bench import FailoverResult
from telemetry.runner import CommandResult
from tests.conftest import make_bgp_summary_json, make_ospf_neighbor_json


def test_healthy_cluster_produces_clean_report(healthy_cluster_runner, tmp_path: Path):
    cluster = collect_cluster_telemetry(runner=healthy_cluster_runner)
    failover = FailoverResult(
        node="r1",
        link_down_iface="eth1",
        target_prefix="2.2.2.2/32",
        expected_failover_via="10.0.13.1 (eth2)",
        initial_nexthop="10.0.12.2 (eth1)",
        failover_nexthop="10.0.13.1",
        failover_iface="eth2",
        converged=True,
        convergence_ms=420.0,
        polls=5,
        link_restored=True,
        timestamp_utc="2026-12-13T00:00:00+00:00",
    )
    report = analyze_telemetry(cluster, failover=failover)
    assert report.healthy is True
    assert report.anomalies == []
    assert report.summary["bgp_peers_established"] == "6/6"
    assert report.summary["ospf_neighbors_full"] == "6/6"

    json_p, md_p = export_report(report, out_dir=tmp_path)
    parsed = json.loads(json_p.read_text(encoding="utf-8"))
    assert parsed["healthy"] is True
    assert "HEALTHY" in md_p.read_text(encoding="utf-8")


def test_detects_peer_down_missing_prefixes_ospf_stuck_and_slow_convergence():
    def _degraded_runner(args: list[str], timeout: float = 10.0) -> CommandResult:
        node = args[2].rsplit("-", 1)[-1]
        cmd = " ".join(args)
        if "show ip bgp summary json" in cmd:
            if node == "r1":
                return CommandResult(
                    0,
                    make_bgp_summary_json(
                        "r1",
                        peer_overrides={
                            "10.0.12.2": {"state": "Active", "pfxRcd": 0},
                            "10.0.13.1": {"state": "Established", "pfxRcd": 0},
                        },
                    ),
                    "",
                    tuple(args),
                )
            return CommandResult(0, make_bgp_summary_json(node), "", tuple(args))
        if "show ip ospf neighbor json" in cmd:
            if node == "r1":
                return CommandResult(
                    0,
                    make_ospf_neighbor_json("r1", state_overrides={"2.2.2.2": "ExStart/-"}),
                    "",
                    tuple(args),
                )
            return CommandResult(0, make_ospf_neighbor_json(node), "", tuple(args))
        return CommandResult(1, "", "unknown", tuple(args))

    cluster = collect_cluster_telemetry(runner=_degraded_runner)
    slow = FailoverResult(
        node="r1",
        link_down_iface="eth1",
        target_prefix="2.2.2.2/32",
        expected_failover_via="10.0.13.1 (eth2)",
        initial_nexthop="10.0.12.2 (eth1)",
        failover_nexthop="10.0.13.1",
        failover_iface="eth2",
        converged=True,
        convergence_ms=2650.0,
        polls=27,
        link_restored=True,
        timestamp_utc="2026-12-13T00:00:00+00:00",
    )
    report = analyze_telemetry(cluster, failover=slow, max_convergence_ms=2000.0)
    assert report.healthy is False
    codes = {a.code for a in report.anomalies}
    assert {
        "BGP_PEER_DOWN",
        "BGP_MISSING_PREFIXES",
        "OSPF_NEIGHBOR_NOT_FULL",
        "SLOW_CONVERGENCE",
    } <= codes


def test_analyzer_cli_flags_malformed_mock_telemetry(tmp_path: Path):
    mock_dir = tmp_path / "broken_mocks"
    mock_dir.mkdir()
    (mock_dir / "r1_bgp.json").write_text(
        '{"ipv4Unicast": {"peers": "BAD_TYPE"}}', encoding="utf-8"
    )
    (mock_dir / "r1_ospf.json").write_text(make_ospf_neighbor_json("r1"), encoding="utf-8")
    for node in ("r2", "r3"):
        (mock_dir / f"{node}_bgp.json").write_text(make_bgp_summary_json(node), encoding="utf-8")
        (mock_dir / f"{node}_ospf.json").write_text(make_ospf_neighbor_json(node), encoding="utf-8")

    out_dir = tmp_path / "reports"
    rc = analyzer_main(["--mock-dir", str(mock_dir), "--output-dir", str(out_dir)])
    assert rc == 1
    report = json.loads((out_dir / "telemetry_report.json").read_text(encoding="utf-8"))
    assert report["healthy"] is False
    assert any(a["code"] == "MALFORMED_TELEMETRY" for a in report["anomalies"])
