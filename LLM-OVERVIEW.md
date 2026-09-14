# LLM-OVERVIEW — frugalos
> Current compressed briefing. Updated 2026-09-13. Agent behavior is defined in `AGENTS.md`. This derived file is not an independent authority.

## What this repo is
Frugalos (also housing the Hermes personal AI assistant system) is a local-first, budgeted job runner and intelligent AI task routing system. It prioritizes local execution (e.g., Ollama, local models) to operate at zero cost, falling back to external/cloud LLMs with transparent cost management, session tracking, quality scoring, and meta-learning features.

## Machine & Host Ownership
No multi-host infrastructure runtime details are specified beyond `homelab.yaml` defining `frugalos` as a service in development with an unmanaged host (`host: unknown`) and standby monitoring via `homelab-api`.

## What is actually built
- **Python Package (`frugalos`)**:
  - Configured via `pyproject.toml` (v0.0.1, requiring Python >= 3.11).
  - Main CLI entry point registered as `frugal = "frugalos.cli:app"`.
  - Core submodules: `cli.py`, `ledger.py` & `ledger_migration.py` (SQLite transaction/cost tracking), `runner.py`, `oracle`, `local`, and policy config (`policy.yaml`, `clarifier_prompt.md`).
  - Dependencies: `typer`, `rich`, `requests`, `pydantic`, `jsonschema`, `pyyaml`, `sqlite-utils`.
- **Hermes AI Assistant Core (`hermes/`)**:
  - Smart Local-First Router (`hermes.routing.router` & `SessionManager`): Tries local Ollama models (`llama3.2:3b`, `llama3.1:8b`, `gemma3`, `qwen2.5-coder:7b`, `deepseek-r1:8b`) before considering cloud APIs (e.g., OpenRouter). Evaluates responses against quality target thresholds (0-10 scale).
  - Storage & Analytics: SQLite databases (`hermes.db`, `model_performance.db`, `cost_optimization_results.db`) for tracking session state, model benchmarks, execution costs, and quality scores.
  - Subsystems: Analytics engine, autonomous operation pipeline, prompt optimization system, and Telegram notification integrations.
- **Testing & Benchmarking Suite**:
  - `test_hermes_complete.py`: Master multi-phase test suite validating infrastructure, APIs, personalization, performance, and fault tolerance.
  - `model_characterization_test.py` & `model_optimizer_suite.py`: Automated performance characterizer measuring speed, token throughput, response quality, and resource efficiency per task category.
  - `cost_optimization_tester.py` & `quick_cost_test.py`: OpenRouter and local cost benchmarking tool.

## Canonical entry points
- **CLI Command**: `frugal` (via `frugalos.cli:app`)
- **Direct Script Entry**: `run_hermes.py`
- **Testing & Benchmarks**:
  - `python3 test_hermes_complete.py`
  - `python3 model_characterization_test.py`
  - `python3 model_optimizer_suite.py`
  - `python3 test_routing_mvp.py`
- **Homelab Contract**: `homelab.yaml`
