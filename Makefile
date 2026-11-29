.PHONY: install test run smoke security soak bench

install:
	python3 -m pip install -r requirements.txt

test:
	python3 -m pytest -q

run:
	python3 -m uvicorn app.main:app --host 0.0.0.0 --port 8000

smoke:
	python3 scripts/smoke_contract.py --base-url http://127.0.0.1:8000

security:
	python3 scripts/security_smoke.py --base-url http://127.0.0.1:8000 --fire-rate-limit

soak:
	python3 scripts/soak.py --duration 60 --concurrency 10

bench:
	python3 scripts/bench.py --challenges-dir benchmarks/challenges