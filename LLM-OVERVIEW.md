<!-- janitor:begin:overview -->
<!-- janitor:fingerprint:overview sha256=5730d6a33ea7f107de45c42e979db7e534eaa424c921b6db6a45caa0d7b9f768 managed=f1fc77dd32297c087a561c5a83c82357f8b1bca6e0a1f7d629023b1fef73c97a -->
# LLM-OVERVIEW — frugalos
> Current compressed briefing. Updated 2026-09-25. Agent behavior is defined in `AGENTS.md`. This derived file is not an independent authority.

## What this repo is

`frugalos` is a local-first, budget-constrained LLM task execution framework and autonomous assistant platform. It centers on zero-cost local execution ("Suit Mode" via Ollama) with schema and k-sample consensus validation, gating paid remote fallback (OpenRouter) behind explicit budget controls. The repository encompasses the foundational `frugalos` CLI and execution runner alongside specifications and implementations for `Hermes`, an expanded backend-agnostic personal AI assistant designed for autonomous idea processing, meta-learning, and session-aware model routing.

## Machine & Host Ownership

Repository evidence specifies multiple host roles and network relationships across designs:
- **Local Host / Execution Node ("Talos")**: Typically envisioned on local hardware (such as an Apple Silicon M4 Mac mini running macOS, or local Linux workstations) running Ollama (`localhost:11434`) for local models (`llama3.1:8b-instruct`, `qwen2.5-coder:7b`). Acts as a dumb execution pipe communicating locally or via private network overlays.
- **Cloud / VM Node ("Hermes")**: Designed in specifications to run on cloud infrastructure (such as an Oracle Cloud Infrastructure / OCI VM) hosting orchestrator brains, background queues, meta-learning, and Web/API layers.
- **Cloud Web Frontend**: Defined in web specs as `frugalos.khamel.com`, connecting to local runner agents across an encrypted Tailscale network.
- **Container / Cluster Runtimes**: Container deployments configured for Docker Compose and Kubernetes via Helm charts (`hermes-ai-assistant`), though repository evidence does not assert any cluster or external endpoint is currently live.

## What is actually built

The codebase contains a mix of functioning Python packages, CLI tools, infrastructure configs, and extensive design specifications:

- **`frugalos` Core Job Runner & CLI**:
  - Command-line interface via Typer/Rich (`frugalos/cli.py`) exposing `frugal run`, `frugal receipts`, and `frugal oracle`.
  - Runner engine (`frugalos/runner.py`) executing jobs with k-sample consensus validation (default 3 samples) and JSON Schema compliance (`frugalos/validators/`).
  - Local adapter interfacing with Ollama APIs (`frugalos/local/ollama_adapter.py`).
  - Ledger system (`frugalos/ledger.py`) tracking runs, tiers, latencies, and token costs in SQLite (`out/receipts.sqlite`).
  - Routing policy definition (`frugalos/policy.yaml`) governing model tiers (T1 local Ollama, T2 remote OpenRouter), consensus thresholds, and privacy tiers (P0–P2).

- **`Hermes` Assistant & Routing System**:
  - Application entry points (`run_hermes.py`, `hermes/app.py`) providing Flask/FastAPI web interfaces and job queue management.
  - Interactive routing CLI and router engine (`hermes/routing/cli.py`, `hermes/core/router.py`) implementing quality scoring (9/10 target), token estimation, and session-aware cost tracking.
  - Subsystems for meta-learning, backend health monitoring, failover, Telegram alerts, and SQLite-backed session tracking (`hermes/data/usage_tracking.db`).

- **Deployment & Infrastructure Assets**:
  - Kubernetes Helm chart (`hermes/deployments/helm/`) supporting horizontal autoscaling, persistence volumes, and ingress configurations.
  - Docker Compose profiles (`deployments/docker-compose.*.yaml`) for staging and production.

- **System Specifications & Architectural Analysis**:
  - Design specifications documenting autonomous workflows (`HERMES_AUTONOMOUS_MODE_SPEC.md`), backend decoupling (`HERMES_BACKEND_AGNOSTIC_SPEC.md`), web agents (`FRUGALOS_WEB_SPEC.md`), and personal assistant schemas (`FRUGALOS_PERSONAL_ASSISTANT_SPEC.md`).
  - Empirical cost analysis (`COST_OPTIMIZATION_ANALYSIS.md`) detailing quality and token costs between local Ollama instances and cloud models.

## Canonical entry points

- **FrugalOS CLI**:
  - Run job: `frugal run --project <project> --goal "<goal>" --context <file> --schema <schema.json> --budget-cents <cents>`
  - View ledger history: `frugal receipts --project <project>`
  - Oracle routing status: `frugal oracle --show`
- **Hermes Server & Web App**:
  - Start server: `python run_hermes.py` (options: `--host`, `--port`, `--debug`, `--init-db`)
  - Alternative package entry: `python -m hermes.app`
  - Database initialization: `python -m hermes.database init`
- **Hermes Local-First Routing CLI**:
  - Interactive CLI: `python3 -m hermes.routing.cli --interactive`
  - Single prompt execution: `python3 -m hermes.routing.cli "<prompt>" [--auto-upgrade] [--session <SESSION_ID>]`
- **HTTP / REST Endpoints**:
  - Hermes Web/API (port 5000): `POST /api/submit`, `GET /api/jobs`, `GET /api/status`, `GET /health`, `GET /api/metrics`
  - Hermes Router API (port 8000): `POST /api/v1/routing/process`, `POST /api/v1/routing/upgrade`, `GET /api/v1/routing/session/<id>`, `GET /api/v1/routing/stats`
  - Hermes Orchestrator/Meta-Learning API (port 8080): `POST /api/orchestrator/conversation`, `POST /api/orchestrator/execute`, `POST /api/metalearning/generate-questions`
- **Test Suites**:
  - `python tests/test_hermes.py`
  - `pytest tests/ -v --cov=hermes`
<!-- janitor:end:overview -->
