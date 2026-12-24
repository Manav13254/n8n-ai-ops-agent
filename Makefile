.PHONY: workflows up import test-local test
workflows:      ## regenerate workflow JSON from scripts/build_workflows.py
	python3 scripts/build_workflows.py
up:
	docker compose up -d
import:          ## import workflows into the compose n8n, then activate 01,02,04 in the UI (03 is the error workflow)
	docker compose exec n8n sh -c 'for f in /workflows/*.json; do n8n import:workflow --input=$$f; done'
test-local:      ## needs: n8n installed (npm i -g n8n), then mock + n8n started
	python3 mock/mock_services.py & sleep 1; N8N_BIN=n8n scripts/run_local.sh
test:
	python3 tests/run_tests.py
