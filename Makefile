.PHONY: test-fast test-go test-py test-fe gate-offline eval-live ci

PYTHON ?= .venv/bin/python
PYTEST ?= .venv/bin/pytest

test-fast:
	$(PYTEST) src/test/test_kernel_failclosed_and_abort.py src/test/test_mcp_typed_contract.py src/test/test_prompt_and_grader_fastpath.py src/test/test_evals_funnel_and_golden200.py src/test/test_production_cicd_and_agentops.py src/test/test_strict_subagent_isolation.py src/test/test_hybrid_review.py -q

test-go:
	cd erp-go && go test -race ./...

test-py:
	$(PYTEST)

test-fe:
	cd frontend && npx tsc --noEmit && npm run build

gate-offline:
	PYTHONPATH=. $(PYTHON) evals/golden_e2e/run_full_e2e.py --validate-only
	PYTHONPATH=. $(PYTHON) -m evals.release_gate --report evals/golden_suite/latest_gate_report.json

eval-live:
	PYTHONPATH=. $(PYTHON) -m evals.golden_suite.run_funnel_eval --mode live --live-judge --limit $${LIMIT:-8} --concurrency $${CONCURRENCY:-2} --output evals/golden_suite/latest_live_funnel_report.json

ci: test-go test-py gate-offline test-fe
