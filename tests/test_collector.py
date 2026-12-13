"""Tests for FRR BGP/OSPF telemetry collection and JSON parsing."""

from __future__ import annotations

import json
from pathlib import Path

from telemetry.collector import (
    collect_cluster_telemetry,
    collect_node_telemetry,
    parse_bgp_summary,
    parse_ospf_neighbors,
)
from telemetry.collector import main as collector_main
from telemetry.runner import CommandResult
from tests.conftest import make_bgp_summary_json, make_ospf_neighbor_json


def test_collect_cluster_healthy(healthy_cluster_runner):
    cluster = collect_cluster_telemetry(runner=healthy_cluster_runner)
    assert len(cluster.routers) == 3
    for snap in cluster.routers:
        assert not snap.errors
        assert len(snap.bgp_peers) == 2
        assert all(p.is_established for p in snap.bgp_peers)
        assert all(p.prefixes_received == 1 for p in snap.bgp_peers)
        assert all(p.uptime_seconds == 125 for p in snap.bgp_peers)
        assert len(snap.ospf_neighbors) == 2
        assert all(n.is_full for n in snap.ospf_neighbors)


def test_parse_bgp_uptime_string_formats():
    payload = json.dumps(
        {
            "ipv4Unicast": {
                "as": 65001,
                "routerId": "1.1.1.1",
                "peers": {
                    "10.0.12.2": {
                        "remoteAs": 65002,
                        "state": "Established",
                        "peerUptime": "01:02:03",
                        "pfxRcd": 2,
                    },
                    "10.0.13.1": {
                        "remoteAs": 65003,
                        "state": "Active",
                        "peerUptime": "never",
                        "pfxRcd": 0,
                    },
                },
            }
        }
    )
    local_as, rid, peers, errs = parse_bgp_summary("r1", payload)
    assert not errs
    assert local_as == 65001
    assert rid == "1.1.1.1"
    by_ip = {p.peer_ip: p for p in peers}
    assert by_ip["10.0.12.2"].uptime_seconds == 3723
    assert by_ip["10.0.12.2"].prefixes_received == 2
    assert by_ip["10.0.13.1"].uptime_seconds == 0
    assert not by_ip["10.0.13.1"].is_established


def test_malformed_json_reports_clean_errors():
    _, _, peers, bgp_errs = parse_bgp_summary("r1", "{not-valid-json")
    assert peers == []
    assert bgp_errs and "invalid BGP summary JSON" in bgp_errs[0]

    nbrs, ospf_errs = parse_ospf_neighbors("r2", json.dumps({"unexpected": {}}))
    assert nbrs == []
    assert ospf_errs and "missing 'neighbors'" in ospf_errs[0]


def test_docker_exec_failure_captures_error():
    def _fail_runner(args: list[str], timeout: float = 10.0) -> CommandResult:
        return CommandResult(1, "", "container not running", tuple(args))

    snap = collect_node_telemetry("r1", runner=_fail_runner)
    assert len(snap.errors) == 2
    assert "BGP telemetry command failed" in snap.errors[0]
    assert "OSPF telemetry command failed" in snap.errors[1]


def test_collector_cli_mock_dir(tmp_path: Path):
    mock_dir = tmp_path / "mocks"
    mock_dir.mkdir()
    for node in ("r1", "r2", "r3"):
        (mock_dir / f"{node}_bgp.json").write_text(make_bgp_summary_json(node), encoding="utf-8")
        (mock_dir / f"{node}_ospf.json").write_text(make_ospf_neighbor_json(node), encoding="utf-8")

    out_file = tmp_path / "out.json"
    rc = collector_main(["--mock-dir", str(mock_dir), "--output", str(out_file)])
    assert rc == 0
    saved = json.loads(out_file.read_text(encoding="utf-8"))
    assert len(saved["routers"]) == 3
