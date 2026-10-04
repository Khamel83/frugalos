# LLM-OVERVIEW — frugalos
> Current compressed briefing. Updated 2026-09-27. Agent behavior is defined in `AGENTS.md`. This derived file is not an independent authority.

## What this repo is
Frugalos is a local-first budgeted execution engine and intelligent model routing system for LLM workloads (`homelab.project/v1`, service kind, lifecycle: `development`). The codebase incorporates both the core `frugalos` budget-ledger job runner and the `hermes` autonomous assistant and routing subsystem. The architecture prioritizes zero-cost local inference via Ollama (evaluating small-footprint models such as `llama3.2:3b`, `llama3.1:8b`, `gemma3`, `qwen2.5-coder:7b`, and `deepseek-r1:8b`), falling back to metered cloud APIs (OpenRouter) only when local quality thresholds fail or task complexity warrants upgrade costs.

## Machine & Host Ownership
No multi-host information is available; `homelab.yaml` records `production.host: unknown`, `managed_by: unknown`, and runtime unit `frugalos` in standby monitoring state, designed to connect locally to Ollama at `http://localhost:11434` and external APIs via environment keys.

## What is actually built
- **Core Frugalos Engine (`frugalos/`)**:
  - `cli.py`: Typer-based command-line interface registered under the console script entry point `frugal`.
  - `runner.py`: Budgeted task runner executing prompts under strict resource policies.
  - `ledger.py` & `ledger_migration.py`: Financial accounting and ledger tracking system backed by SQLite via `sqlite-utils`.
  - `policy.yaml`: Configuration determining model tier cutoffs, fallback budgets, and invocation rules.
  - `local/` & `oracle/`: Execution backend implementations separating local daemon execution from remote oracle/cloud providers.
  - `prompts/` & `clarifier_prompt.md`: Templated prompt workflows for intent clarification and query structuring.
- **Hermes Assistant & Local-First Routing (`hermes/`)**:
  - `LocalFirstRouter` (`hermes.routing.router`): Evaluates tasks locally, scores output quality (0–10 scale, 9/10 target threshold), and transparently computes upgrade cost deltas before triggering cloud calls.
  - `Session` & `SessionManager` (`hermes.routing.session`): Maintains multi-task session state, task counters, and cost rollups across consecutive prompts.
  - `hermes/analytics/`: Performance tracking, reliability scoring, and response time metrics.
- **Persistence & Databases**:
  - `hermes.db`: Main application state and task queue store.
  - `cost_optimization_results.db`: Detailed cost comparison records between local and remote completions.
  - `model_performance.db`: Benchmark database storing `ModelPerformance` metrics (response time, quality score, tokens/sec, success rates).
- **Benchmarking & Optimization Testbeds**:
  - `model_characterization_test.py`: Benchmark harness testing local models against categorized task suites (e.g., speed, coding, reasoning).
  - `model_optimizer_suite.py`: Asynchronous evaluation suite compiling performance metrics across models.
  - `quick_cost_test.py` & `cost_optimization_tester.py`: OpenRouter API cost auditing against local baselines.
  - `test_hermes_complete.py`: Master 9-phase integration test suite covering infrastructure, model integration, APIs, and error recovery.
- **Packaging & Standards**:
  - `pyproject.toml`: Configured for Python >= 3.11 using `setuptools`. Dependencies: `typer>=0.12.5`, `rich>=13.7.1`, `requests>=2.32.3`, `pydantic>=2.8.2`, `jsonschema>=4.23.0`, `pyyaml>=6.0.2`, `sqlite-utils>=3.36`.
  - `homelab.yaml`: Standard Homelab project contract (`frugalos`), with sanitized observation sinks reporting to `homelab-api:/observations`.

## Canonical entry points
- **CLI Application**: `frugal` (runs `frugalos.cli:app`).
- **Hermes Runtime**: `python3 run_hermes.py` (launches the assistant runtime).
- **Routing MVP Verification**: `python3 test_routing_mvp.py` (validates local model fallback and routing thresholds).
- **Full Integration Test**: `python3 test_hermes_complete.py` (validates end-to-end Hermes subsystems).
- **Session Debugging**: `python3 test_debug.py` (verifies session state persistence and task accounting).
- **Model Characterization**: `python3 model_characterization_test.py` (profiles local Ollama models).
- **Model Optimization Suite**: `python3 model_optimizer_suite.py` (generates comparative performance matrices).
- **Editable Installation**: `python3 -m pip install -e .`
