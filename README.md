# L3 Routing & Telemetry Lab (`l3-routing-telemetry-lab`)

[![CI](https://github.com/yashsudheerdixit/l3-routing-telemetry-lab/actions/workflows/ci.yml/badge.svg)](https://github.com/yashsudheerdixit/l3-routing-telemetry-lab/actions/workflows/ci.yml)
![Python 3.10+](https://img.shields.io/badge/Python-3.10%2B-3776AB?style=flat&logo=python&logoColor=white)
![FRRouting](https://img.shields.io/badge/FRRouting-OSPF%20%2B%20eBGP-009688?style=flat)

A minimal, production-structured **Containerlab + FRRouting (FRR)** lab with **OSPF Area 0 + eBGP** convergence, automated **Python network telemetry collection**, **link-flap failover benchmarking**, and **structured anomaly analysis** using only the Python standard library (`pytest` + `ruff` for test/lint).

---

## Architecture Overview

Three FRRouting routers (`r1`, `r2`, `r3`) form a full Layer-3 triangle running **OSPF Area 0** on all point-to-point links/loopbacks and **eBGP** across autonomous systems `AS 65001`–`AS 65003`:

```mermaid
flowchart LR
  R1["r1 (AS 65001)\nlo: 1.1.1.1/32"]
  R2["r2 (AS 65002)\nlo: 2.2.2.2/32"]
  R3["r3 (AS 65003)\nlo: 3.3.3.3/32"]

  R1 -->|"eth1 10.0.12.1/30 <-> eth1 10.0.12.2/30"| R2
  R2 -->|"eth2 10.0.23.1/30 <-> eth1 10.0.23.2/30"| R3
  R3 -->|"eth2 10.0.13.1/30 <-> eth2 10.0.13.2/30"| R1
```

### Key Components
- **`topology.clab.yml` & `configs/r{1,2,3}/`:** FRR `daemons` (`zebra`, `bgpd`, `ospfd`), `vtysh.conf`, and `frr.conf` (`no bgp ebgp-requires-policy`, OSPF Area 0 `network point-to-point`).
- **`src/telemetry/collector.py`:** Runs `docker exec clab-l3-routing-lab-<node> vtysh -c "show ip bgp summary json"` and `show ip ospf neighbor json`, parsing peer states, uptimes, and received prefix counts into frozen dataclasses (`BgpPeerStatus`, `OspfNeighborStatus`).
- **`src/telemetry/failover_bench.py`:** Brings down `r1:eth1` (`ip link set eth1 down`), polls `show ip route json` every `100ms` until `2.2.2.2/32` reconverges via `r3` (`10.0.13.1` on `eth2`), records convergence latency in ms, and always restores `eth1` in a `finally` block.
- **`src/telemetry/analyzer.py`:** Flags `BGP_PEER_DOWN`, `OSPF_NEIGHBOR_NOT_FULL`, `BGP_MISSING_PREFIXES`, `MALFORMED_TELEMETRY`, and `SLOW_CONVERGENCE` (`> 2000ms`), exporting JSON + Markdown reports to `reports/`.

---

## Prerequisites

- **Linux host / WSL2** with **Docker** and **Containerlab** (`containerlab version`) to run the live FRR topology.
- **Python 3.10+** (standard library only for runtime; `pytest` + `ruff` via `requirements-dev.txt` for tests and linting).

---

## Quickstart

```bash
# 1. Deploy the 3-router FRR Containerlab topology
make up

# 2. Collect BGP/OSPF telemetry & export reports/telemetry_report.{json,md}
make telemetry

# 3. Run the link-flap failover benchmark (takes r1:eth1 down -> measures ms -> restores link)
make failover

# 4. Run mocked unit tests and ruff linter (works offline without Docker)
make test
make lint

# 5. Tear down the topology
make down
```

---

## Sample Telemetry Output

> `[RUN_LOCALLY]` — Sample output format shown below for structure reference only. Run `make telemetry` and `make failover` against the live Containerlab topology to record real timings on your host.

```text
[RUN_LOCALLY] make failover
Failover benchmark (r1:eth1 -> 2.2.2.2/32): <MEASURED_MS>ms
Healthy=True | Anomalies=0
Exported: reports/telemetry_report.json and reports/telemetry_report.md
```

Sample Markdown report schema written to `reports/telemetry_report.md`:

```markdown
# L3 Routing Telemetry & Convergence Report

- **Status:** **HEALTHY**
- **Routers Checked:** `3`
- **BGP Peers Established:** `6/6`
- **OSPF Neighbors Full:** `6/6`
- **Failover Benchmark (`r1:eth1` -> `2.2.2.2/32`):** `<RUN_LOCALLY_MS> ms`
```

---

## Debugging Malformed BGP State Transitions with `pdb`

To step through how `collector.py` and `analyzer.py` catch corrupted or unexpected `vtysh` JSON payloads offline:

1. Create a broken fixture directory (or point to any test fixture JSON with `"peers": "BAD_TYPE"` or `"state": "Active"`):
   ```bash
   mkdir -p /tmp/debug_mocks
   echo '{"ipv4Unicast": {"as": 65001, "routerId": "1.1.1.1", "peers": {"10.0.12.2": {"remoteAs": 65002, "state": "Active", "pfxRcd": 0}}}}' > /tmp/debug_mocks/r1_bgp.json
   echo '{"neighbors": {}}' > /tmp/debug_mocks/r1_ospf.json
   ```
2. Launch Python's built-in debugger on `analyzer.py`:
   ```bash
   PYTHONPATH=src python3 -m pdb -m telemetry.analyzer --mock-dir /tmp/debug_mocks --nodes r1
   ```
3. Set breakpoints on BGP parsing and anomaly classification inside `(Pdb)`:
   ```text
   (Pdb) b src/telemetry/collector.py:parse_bgp_summary
   (Pdb) b src/telemetry/analyzer.py:analyze_telemetry
   (Pdb) c
   (Pdb) p payload
   (Pdb) n
   (Pdb) p anomalies
   ```
