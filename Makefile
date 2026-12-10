PYTHON ?= python3.11
VENV   := .venv
PY     := $(VENV)/bin/python

.PHONY: setup test eval report lint pipeline rag-scale

setup:            ## create the virtualenv and install the package with dev tools
	$(PYTHON) -m venv $(VENV)
	$(PY) -m pip install --quiet --upgrade pip
	$(PY) -m pip install --quiet -e ".[dev]"

test:             ## unit tests
	$(PY) -m pytest

eval:             ## run all golden sets, write reports/, then enforce the quality gate
	$(PY) -m aiq.evals.runner run
	$(PY) -m aiq.evals.runner gate

pipeline:         ## run the whole chain on one release candidate (CANDIDATE=R1 by default)
	$(PY) -m aiq.pipeline run --candidate $(or $(CANDIDATE),R1)

rag-scale:        ## RAG bot end to end on the generated 1017-page PDF; report in outputs/rag_scale/
	$(PY) -m aiq.evals.rag_scale run

report:           ## re-render reports/eval_report.md from reports/eval_results.json
	$(PY) -m aiq.report

lint:
	$(PY) -m ruff check .
	$(PY) -m ruff format --check .
