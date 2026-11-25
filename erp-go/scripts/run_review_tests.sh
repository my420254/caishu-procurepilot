#!/bin/bash
set -euo pipefail
cd /home/yang/ERP-AGENT-open-source
.venv/bin/python -m unittest src.test.test_hybrid_review.HybridReviewTests.test_clear_rules_and_mixed_definition src.test.test_sandbox_lifecycle.HarnessReviewSelectionTests -v
