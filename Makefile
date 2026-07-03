PYTHON ?= python3.12
DIST_DIR := dist
LAMBDA_ZIP := $(DIST_DIR)/lambda.zip

.PHONY: help install lint fmt test build tf-init tf-validate tf-plan tf-apply clean

help: ## Show available targets
	@grep -E '^[a-zA-Z_-]+:.*## ' $(MAKEFILE_LIST) | awk 'BEGIN {FS = ":.*## "}; {printf "\033[36m%-14s\033[0m %s\n", $$1, $$2}'

install: ## Install the package with dev dependencies
	$(PYTHON) -m pip install -e ".[dev]"

lint: ## Run ruff checks
	ruff check src tests
	ruff format --check src tests

fmt: ## Auto-format the codebase
	ruff format src tests
	ruff check --fix src tests

test: ## Run the test suite
	pytest

build: ## Package the Lambda deployment artifact
	rm -rf $(DIST_DIR)
	mkdir -p $(DIST_DIR)
	cd src && zip -rq ../$(LAMBDA_ZIP) . -x '*__pycache__*' -x '*.pyc'
	@echo "Built $(LAMBDA_ZIP)"

tf-init: ## Initialize Terraform (no backend)
	terraform -chdir=infra init -backend=false

tf-validate: tf-init ## Validate the Terraform configuration
	terraform -chdir=infra fmt -check -recursive
	terraform -chdir=infra validate

tf-plan: ## Plan the Terraform deployment
	terraform -chdir=infra plan

tf-apply: ## Apply the Terraform deployment
	terraform -chdir=infra apply

clean: ## Remove build and test artifacts
	rm -rf $(DIST_DIR) .pytest_cache .ruff_cache .coverage
	find . -type d -name __pycache__ -prune -exec rm -rf {} +
