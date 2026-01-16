PY ?= python

lint:
	$(PY) -m compileall omega scripts tests

test:
	$(PY) -m unittest tests.smoke_core

run-dry:
	$(PY) -m omega start --config config/core.yaml --dry-run

doctor:
	$(PY) -m omega doctor --config config/core.yaml
