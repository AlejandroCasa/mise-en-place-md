.PHONY: install dev dev-pg test test-pg test-e2e check check-container docker

install:
	uv sync --frozen

dev:
	uv run uvicorn app.main:app --host 127.0.0.1 --port $${MISE_PORT:-8001} --reload

dev-pg:
	docker compose up -d postgres
	uv run alembic upgrade head
	uv run uvicorn app.main:app --host 127.0.0.1 --port $${MISE_PORT:-8001} --reload

test:
	uv run pytest --cov-fail-under=90
	node --test tests/frontend/frontend.test.mjs

test-pg:
	uv run python -m scripts.run_pg_tests

test-e2e:
	MISE_REQUIRE_E2E=1 uv run pytest tests/test_playwright_e2e.py --no-cov

check:
	test ! -f /mnt/c/Users/acasa/.gemini/config/skills/quality-gate-and-commit/scripts/verify_repo_standard.py || python3 /mnt/c/Users/acasa/.gemini/config/skills/quality-gate-and-commit/scripts/verify_repo_standard.py .
	uv lock --check
	uv run ruff check .
	uv run ruff format --check .
	uv run mypy --strict app tests scripts
	uv run xenon --max-absolute B --max-modules A --max-average A app/
	uv run bandit -c pyproject.toml -r app/
	uvx semgrep scan --config p/python --config p/owasp-top-ten --error app/
	uv run pip-audit
	gitleaks detect --no-banner
	zizmor .github/workflows/
	conftest test Dockerfile --policy policy/docker.rego
	conftest test k8s/ --policy policy/k8s.rego
	conftest verify --policy policy
	! command -v opa >/dev/null 2>&1 || opa test policy/ -v
	uv run pytest --cov-fail-under=90
	node --test tests/frontend/frontend.test.mjs

check-container:
	docker build -t mise-en-place-md:ci .
	conftest test Dockerfile --policy policy/docker.rego
	trivy image --severity CRITICAL,HIGH --ignore-unfixed --exit-code 1 mise-en-place-md:ci

docker:
	docker compose up --build -d
