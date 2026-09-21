# LLM-OVERVIEW — frugalos
> Current compressed briefing. Updated 2026-09-19. Agent behavior is defined in `AGENTS.md`. This derived file is not an independent authority.

## What this repo is
`frugalos` is a local-first budgeted job runner for LLM tasks that operates alongside `hermes`, a personal AI assistant and smart routing subsystem. The system minimizes operational inference costs and preserves data privacy by prioritizing local model execution (via Ollama) and evaluating response quality against target thresholds before conditionally escalating requests to paid cloud providers (via OpenRouter). In the Homelab ecosystem contract (`homelab.yaml`), it is defined under schema `homelab.project/v1` as a `service` kind owned by `homelab`, currently in the `development` lifecycle stage with standby monitoring.

## Machine & Host Ownership
There is no multi-host information available; `homelab.yaml` records production host as `unknown`, managed_by as `unknown`, and monitoring state as `standby`.

## What is actually built
The repository contains two interconnected Python packages (`frugalos` and `hermes`), SQLite databases for financial and performance accounting, and an empirical benchmarking and evaluation framework:

- **Packaging & Contract Configuration (`pyproject.toml`, `homelab.yaml`)**:
  - Configured as Python package `frugalos` (v0.0.1, requires Python >=3.11) using `setuptools.build_meta`.
  - Dependencies: `typer>=0.12.5`, `rich>=13.7.1`, `requests>=2.32.3`, `pydantic>=2.8.2`, `jsonschema>=4.23.0`, `pyyaml>=6.0.2`, `sqlite-utils>=3.36`.
  - Exposes console entry point `frugal = "frugalos.cli:app"`.
  - Homelab metadata: Unit `frugalos`, event sink `homelab-api:/observations`, health checks empty, secret consumer `frugalos`.

- **`frugalos` Core Framework (`frugalos/`)**:
  - `cli.py`: Typer and Rich-driven CLI implementing the `frugal` command interface.
  - `runner.py`: Budget-aware task executor enforcing spending constraints and escalation policies.
  - `ledger.py` & `ledger_migration.py`: Financial accounting ledger tracking token usage, transactions, and cost consumption using `sqlite-utils`.
  - `policy.yaml`: Declarative policy rules defining budget ceilings, model priority, and fallback rules.
  - `local/`: Inference adapter for local backends (Ollama).
  - `oracle/`: External inference adapter for remote cloud backends (OpenRouter).
  - `clarifier_prompt.md` & `prompts/`: Template prompts for prompt clarification, task structuring, and cost optimization.

- **`hermes` Assistant & Routing Subsystem (`hermes/`)**:
  - `hermes.routing.router.LocalFirstRouter`: Routing engine evaluating prompts sequentially against local Ollama models (`llama3.2:3b`, `llama3.1:8b`, `gemma3:latest`, `qwen2.5-coder:7b`, `deepseek-r1:8b`) via `http://localhost:11434`. Assesses output on a 0–10 quality scale against a 9.0/10 threshold before recommending cloud upgrades.
  - `hermes.routing.session.Session` & `session_manager`: Tracks session-level context, task counts, cumulative costs, and quality metrics across multi-turn interactions.
  - `hermes/analytics/`: Performance, cost optimization, and routing telemetry.
  - Fault tolerance & notification logic: Circuit breakers, exponential backoff, error categorization, and Telegram notification integrations.

- **Persistence Layer (SQLite Databases)**:
  - `hermes.db`: Stores runtime sessions, prompt executions, and assistant state.
  - `model_performance.db`: Stores benchmarking telemetry schema `ModelPerformance` (`model_name`, `task_category`, `success_rate`, `avg_response_time`, `avg_quality_score`, `avg_tokens_per_second`, `reliability_score`, `resource_efficiency`, `total_tests`, `last_updated`).
  - `cost_optimization_results.db`: Stores empirical trade-off measurements across local vs. cloud executions.

- **Testing, Benchmarking, and Optimization Suites**:
  - `model_characterization_test.py`: Characterization suite testing local models against categorized workloads (speed, coding, reasoning).
  - `quick_cost_test.py`: Cloud pricing evaluation querying OpenRouter API (`https://openrouter.ai/api/v1/chat/completions`) using `OPENROUTER_API_KEY`.
  - `model_optimizer_suite.py`: Multi-model optimizer aggregating throughput, latency, and reliability statistics into `model_performance.db`.
  - `test_routing_mvp.py` & `test_debug.py`: Functional verification tests for `LocalFirstRouter` routing states and session persistence.
  - `test_hermes_complete.py`: Master test suite covering infrastructure, core application, model integration, APIs, personalization, and error recovery.
  - `cost_optimization_tester.py`, `comprehensive_auto_test_suite.py`, `debug_cloud_test.py`: Automated performance and cloud adapter verification scripts.

## Canonical entry points
- `frugal`: CLI application entry point defined via `pyproject.toml` pointing to `frugalos.cli:app`.
- `run_hermes.py`: Standalone launcher script for the Hermes AI assistant.
- `hermes.routing.router.LocalFirstRouter`: Core programmatic interface for prompt routing, local evaluation, and escalation analysis.
- `test_hermes_complete.py`: Master end-to-end testing suite (`python test_hermes_complete.py`).
- `model_characterization_test.py`: Benchmarking tool evaluating local Ollama model capabilities.
- `model_optimizer_suite.py`: Automated model performance profiling and metric aggregation suite.
