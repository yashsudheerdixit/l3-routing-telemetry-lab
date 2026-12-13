.PHONY: up down telemetry failover test lint

PYTHON ?= python3
CLAB ?= containerlab
TOPOLOGY ?= topology.clab.yml

up:
	sudo $(CLAB) deploy -t $(TOPOLOGY)

down:
	sudo $(CLAB) destroy -t $(TOPOLOGY) --cleanup

telemetry:
	PYTHONPATH=src $(PYTHON) -m telemetry.analyzer --output-dir reports

failover:
	PYTHONPATH=src $(PYTHON) -m telemetry.failover_bench --output reports/failover_latest.json --wait-restore 20
	PYTHONPATH=src $(PYTHON) -m telemetry.analyzer --failover-json reports/failover_latest.json --output-dir reports

test:
	pytest -v

lint:
	ruff check src tests
