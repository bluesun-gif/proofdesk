.PHONY: up down logs test lint eval dev-api dev-web

up:
	docker compose up --build

down:
	docker compose down

logs:
	docker compose logs -f

test:
	cd backend && pytest -v

lint:
	cd backend && ruff check app tests
	cd frontend && npm run lint

eval:
	@echo "Evaluation runner will be implemented in Gate 2 (Day 2)."
	@exit 1

dev-api:
	cd backend && uvicorn app.main:app --reload --host 127.0.0.1 --port 8000

dev-web:
	cd frontend && npm run dev
