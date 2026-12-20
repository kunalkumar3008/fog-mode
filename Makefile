.PHONY: test check backtest clean

PYTHON ?= python3
NODE ?= node

# Fast regression suite.
test:
	cd backend && AWS_DEFAULT_REGION=ap-south-1 $(PYTHON) -m unittest discover -s tests -v

# Static checks that do not require AWS credentials or deployment.
check: test
	$(PYTHON) -m compileall -q backend scripts
	$(NODE) --check frontend/app.js
	$(PYTHON) -c 'import json, pathlib; [json.loads(p.read_text()) for p in pathlib.Path("backend/data").glob("*.json")]; [json.loads(p.read_text()) for p in pathlib.Path("frontend").glob("*.json")]; print("JSON files valid")'
	$(PYTHON) scripts/check_template.py
	$(PYTHON) scripts/check_frontend.py
	$(PYTHON) scripts/check_metrics.py

# Regenerate the seeded synthetic evaluation report.
backtest:
	cd backend && $(PYTHON) backtest.py
	$(PYTHON) scripts/sync_metrics.py

clean:
	find . -type d -name __pycache__ -prune -exec rm -rf {} +
	find . -type d -name .pytest_cache -prune -exec rm -rf {} +
