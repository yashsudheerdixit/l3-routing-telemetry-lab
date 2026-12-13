"""Tests for link-flap convergence benchmarking and interface restoration."""

from __future__ import annotations

from telemetry.failover_bench import extract_route_nexthops, run_failover_benchmark
from telemetry.runner import CommandResult
from tests.conftest import make_route_json


def test_failover_benchmark_reconverges_via_r3():
    commands_seen: list[str] = []
    link_is_down = False
    poll_count = 0
    now = [100.0]

    def _fake_clock() -> float:
        return now[0]

    def _fake_sleep(secs: float) -> None:
        now[0] += secs

    def _runner(args: list[str], timeout: float = 10.0) -> CommandResult:
        nonlocal link_is_down, poll_count
        cmd = " ".join(args)
        commands_seen.append(cmd)
        if "show ip route json" in cmd:
            if not link_is_down:
                r_init = make_route_json("2.2.2.2/32", "10.0.12.2", "eth1")
                return CommandResult(0, r_init, "", tuple(args))
            poll_count += 1
            if poll_count < 3:
                r_stale = make_route_json("2.2.2.2/32", "10.0.12.2", "eth1", selected=False)
                return CommandResult(0, r_stale, "", tuple(args))
            r_backup = make_route_json("2.2.2.2/32", "10.0.13.1", "eth2", selected=True)
            return CommandResult(0, r_backup, "", tuple(args))
        if "ip link set eth1 down" in cmd:
            link_is_down = True
            return CommandResult(0, "", "", tuple(args))
        if "ip link set eth1 up" in cmd:
            link_is_down = False
            return CommandResult(0, "", "", tuple(args))
        return CommandResult(1, "", f"unexpected: {cmd}", tuple(args))

    res = run_failover_benchmark(
        poll_interval_ms=100.0,
        timeout_ms=5000.0,
        runner=_runner,
        clock=_fake_clock,
        sleeper=_fake_sleep,
    )
    assert res.converged is True
    assert res.link_restored is True
    assert res.initial_nexthop == "10.0.12.2 (eth1)"
    assert res.failover_nexthop == "10.0.13.1"
    assert res.failover_iface == "eth2"
    assert res.polls == 3
    assert res.convergence_ms == 200.0
    assert any("ip link set eth1 up" in c for c in commands_seen)


def test_failover_timeout_still_restores_link():
    commands_seen: list[str] = []
    link_is_down = False
    now = [0.0]

    def _clock() -> float:
        return now[0]

    def _sleep(secs: float) -> None:
        now[0] += secs

    def _runner(args: list[str], timeout: float = 10.0) -> CommandResult:
        nonlocal link_is_down
        cmd = " ".join(args)
        commands_seen.append(cmd)
        if "show ip route json" in cmd:
            if not link_is_down:
                r_init = make_route_json("2.2.2.2/32", "10.0.12.2", "eth1")
                return CommandResult(0, r_init, "", tuple(args))
            return CommandResult(0, "{}", "", tuple(args))
        if "ip link set eth1 down" in cmd:
            link_is_down = True
            return CommandResult(0, "", "", tuple(args))
        if "ip link set eth1 up" in cmd:
            link_is_down = False
            return CommandResult(0, "", "", tuple(args))
        return CommandResult(1, "", "unexpected", tuple(args))

    res = run_failover_benchmark(
        poll_interval_ms=100.0,
        timeout_ms=300.0,
        runner=_runner,
        clock=_clock,
        sleeper=_sleep,
    )
    assert res.converged is False
    assert res.link_restored is True
    assert res.error and "did not reconverge" in res.error
    assert any("ip link set eth1 up" in c for c in commands_seen)


def test_extract_route_nexthops_handles_corrupt_json():
    assert extract_route_nexthops("{bad", "2.2.2.2/32") == []
