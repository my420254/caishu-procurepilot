.PHONY: test-fast test-go test-py test-fe gate-offline eval-live ci

PYTHON ?= .venv/bin/python
PYTEST ?= .venv/bin/pytest

test-fast:
	$(PYTEST) src/test/test_agentops_closed_loop.py src/test/test_production_cicd_and_agentops.py src/test/test_strict_subagent_isolation.py src/test/test_hybrid_review.py -q

test-go:
	cd erp-go && go test -race ./...

test-py:
	$(PYTEST)

test-fe:
	cd frontend && npx tsc --noEmit && npm run build

gate-offline:
	PYTHONPATH=. $(PYTHON) -m evals.release_gate --report evals/golden_suite/latest_gate_report.json

eval-live:
	PYTHONPATH=. $(PYTHON) -m evals.golden_suite.run_funnel_eval --mode live --limit $${LIMIT:-10} --concurrency $${CONCURRENCY:-3} --output evals/golden_suite/latest_live_funnel_report.json

ci: test-go test-py gate-offline test-fe
