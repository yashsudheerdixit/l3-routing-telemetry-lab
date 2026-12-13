"""Shared subprocess execution helpers for Containerlab FRR containers."""

from __future__ import annotations

import subprocess
from dataclasses import dataclass
from typing import Protocol

DEFAULT_CONTAINER_PREFIX = "clab-l3-routing-lab"


@dataclass(frozen=True)
class CommandResult:
    """Captured result from executing a shell or container command."""

    returncode: int
    stdout: str
    stderr: str
    command: tuple[str, ...]


class CommandRunner(Protocol):
    """Callable interface for running CLI commands (injectable for tests)."""

    def __call__(self, args: list[str], timeout: float = 10.0) -> CommandResult: ...


def default_command_runner(args: list[str], timeout: float = 10.0) -> CommandResult:
    """Run a command via subprocess with captured UTF-8 text output."""
    try:
        proc = subprocess.run(
            args,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
        )
        return CommandResult(
            returncode=proc.returncode,
            stdout=proc.stdout,
            stderr=proc.stderr,
            command=tuple(args),
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return CommandResult(
            returncode=1,
            stdout="",
            stderr=str(exc),
            command=tuple(args),
        )


def container_name(node: str, prefix: str = DEFAULT_CONTAINER_PREFIX) -> str:
    """Return the Containerlab Docker container name for a router node."""
    return f"{prefix}-{node}"


def docker_exec(
    node: str,
    cmd_args: list[str],
    runner: CommandRunner | None = None,
    prefix: str = DEFAULT_CONTAINER_PREFIX,
    timeout: float = 10.0,
) -> CommandResult:
    """Execute a command inside a Containerlab FRR router container."""
    exec_fn = runner or default_command_runner
    full_cmd = ["docker", "exec", container_name(node, prefix), *cmd_args]
    return exec_fn(full_cmd, timeout=timeout)
