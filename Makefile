REGISTRY ?= us-docker.pkg.dev/PROJECT_ID/agent-platform
VERSION  ?= 0.1.0

.PHONY: test lint fmt images diagrams

test:
	cd control-plane && pytest -q
	cd sandbox && pytest -q

lint:
	cd control-plane && ruff check . && ruff format --check .
	cd sandbox && ruff check . && ruff format --check .

fmt:
	cd control-plane && ruff format .
	cd sandbox && ruff format .
	terraform fmt -recursive deploy/terraform

images:
	docker build -t $(REGISTRY)/agent-platform:$(VERSION) control-plane
	docker build -t $(REGISTRY)/coding-agent-sandbox:$(VERSION) sandbox

diagrams:  # needs: pip install diagrams, and Graphviz
	python docs/diagrams/architecture.py
