"""Shared FRR vtysh JSON fixtures and fake command runners for unit tests."""

from __future__ import annotations

import json
from typing import Any

import pytest

from telemetry.runner import CommandResult

ROUTER_META = {
    "r1": {
        "as": 65001,
        "router_id": "1.1.1.1",
        "bgp_peers": {
            "10.0.12.2": {"remoteAs": 65002, "pfx": 1},
            "10.0.13.1": {"remoteAs": 65003, "pfx": 1},
        },
        "ospf_neighbors": {
            "2.2.2.2": {"iface": "eth1:10.0.12.1", "addr": "10.0.12.2"},
            "3.3.3.3": {"iface": "eth2:10.0.13.2", "addr": "10.0.13.1"},
        },
    },
    "r2": {
        "as": 65002,
        "router_id": "2.2.2.2",
        "bgp_peers": {
            "10.0.12.1": {"remoteAs": 65001, "pfx": 1},
            "10.0.23.2": {"remoteAs": 65003, "pfx": 1},
        },
        "ospf_neighbors": {
            "1.1.1.1": {"iface": "eth1:10.0.12.2", "addr": "10.0.12.1"},
            "3.3.3.3": {"iface": "eth2:10.0.23.1", "addr": "10.0.23.2"},
        },
    },
    "r3": {
        "as": 65003,
        "router_id": "3.3.3.3",
        "bgp_peers": {
            "10.0.23.1": {"remoteAs": 65002, "pfx": 1},
            "10.0.13.2": {"remoteAs": 65001, "pfx": 1},
        },
        "ospf_neighbors": {
            "2.2.2.2": {"iface": "eth1:10.0.23.2", "addr": "10.0.23.1"},
            "1.1.1.1": {"iface": "eth2:10.0.13.1", "addr": "10.0.13.2"},
        },
    },
}


def make_bgp_summary_json(
    node: str,
    peer_overrides: dict[str, dict[str, Any]] | None = None,
) -> str:
    """Build realistic FRR `show ip bgp summary json` payload for a lab node."""
    meta = ROUTER_META[node]
    peers: dict[str, Any] = {}
    for ip, cfg in meta["bgp_peers"].items():
        entry: dict[str, Any] = {
            "remoteAs": cfg["remoteAs"],
            "msgRcvd": 42,
            "msgSent": 41,
            "peerUptimeMsec": 125000,
            "state": "Established",
            "pfxRcd": cfg["pfx"],
        }
        if peer_overrides and ip in peer_overrides:
            entry.update(peer_overrides[ip])
        peers[ip] = entry
    return json.dumps(
        {
            "ipv4Unicast": {
                "routerId": meta["router_id"],
                "as": meta["as"],
                "peers": peers,
            }
        }
    )


def make_ospf_neighbor_json(
    node: str,
    state_overrides: dict[str, str] | None = None,
) -> str:
    """Build realistic FRR `show ip ospf neighbor json` payload for a lab node."""
    meta = ROUTER_META[node]
    neighbors: dict[str, list[dict[str, Any]]] = {}
    for nbr_id, cfg in meta["ospf_neighbors"].items():
        state = (state_overrides or {}).get(nbr_id, "Full/-")
        neighbors[nbr_id] = [
            {
                "priority": 1,
                "nbrState": state,
                "deadTimeMsec": 38000,
                "address": cfg["addr"],
                "ifaceName": cfg["iface"],
            }
        ]
    return json.dumps({"neighbors": neighbors})


def make_route_json(prefix: str, ip: str, iface: str, selected: bool = True) -> str:
    """Build realistic FRR `show ip route json` payload for a single prefix."""
    return json.dumps(
        {
            prefix: [
                {
                    "prefix": prefix,
                    "protocol": "bgp",
                    "selected": selected,
                    "installed": selected,
                    "nexthops": [{"ip": ip, "interfaceName": iface, "active": selected}],
                }
            ]
        }
    )


@pytest.fixture
def healthy_cluster_runner():
    """Return a fake CommandRunner serving healthy BGP & OSPF JSON for r1, r2, r3."""

    def _run(args: list[str], timeout: float = 10.0) -> CommandResult:
        container = args[2]
        node = container.rsplit("-", 1)[-1]
        cmd_str = " ".join(args)
        if "show ip bgp summary json" in cmd_str:
            return CommandResult(0, make_bgp_summary_json(node), "", tuple(args))
        if "show ip ospf neighbor json" in cmd_str:
            return CommandResult(0, make_ospf_neighbor_json(node), "", tuple(args))
        return CommandResult(1, "", f"unexpected command: {cmd_str}", tuple(args))

    return _run
