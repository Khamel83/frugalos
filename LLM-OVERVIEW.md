# LLM-OVERVIEW — frugalos
> Current compressed briefing. Updated 2026-10-04. Agent behavior is defined in `AGENTS.md`. This derived file is not an independent authority.

## What this repo is
Frugalos is a Python 3.11+ project described by its package metadata as a **local-first, budgeted job runner for LLM tasks**. The repository also contains a substantial historical `hermes/` subsystem and numerous experimental/model-characterization scripts, but the observed checked-in package and console entry point are under `frugalos/`.

The codebase combines:
- Local-first LLM task execution.
- Backend-independent model/provider selection.
- Session and cost tracking.
- Job/queue-oriented operation.
- Meta-learning and autonomous-operation documentation.
- SQLite persistence for Hermes/cost/model-performance data.
- Optional local Ollama execution and remote OpenRouter-style HTTP execution.
- Homelab project metadata describing a service named `frugalos`.

`README.md` presents Hermes as a production-ready personal AI assistant, but the repository’s current status probe is disabled and no live health or deployment evidence is available. Production readiness should therefore be treated as historical/design intent, not independently verified runtime status.

## Machine & Host Ownership
No multi-host information is available. The only host configuration observed is the test/client assumption `http://localhost:11434` for Ollama; the homelab project explicitly leaves production host and manager as `unknown`, with monitoring in `standby` and no registered health checks.

## What is actually built

### Package and command-line surface
The distributable package is declared in `pyproject.toml`:

- Project: `frugalos`
- Version: `0.0.1`
- Python: `>=3.11`
- Build backend: Setuptools
- Included package namespace: `frugalos*`
- Console script: `frugal = frugalos.cli:app`

The top-level package contains:
- `frugalos/__init__.py`
- `frugalos/cli.py`
- `frugalos/runner.py`
- `frugalos/ledger.py`
- `frugalos/ledger_migration.py`
- `frugalos/policy.yaml`
- `frugalos/clarifier_prompt.md`
- `frugalos/prompts/`
- `frugalos/local/`
- `frugalos/oracle/`

The exact function and route definitions inside these files were not included in the supplied source sample, so their internal contracts cannot be stated beyond the observed module boundaries.

### Runtime dependencies
Declared runtime dependencies are:

- `typer>=0.12.5` — CLI application framework.
- `rich>=13.7.1` — formatted terminal output.
- `requests>=2.32.3` — synchronous HTTP client calls.
- `pydantic>=2.8.2` — data validation/model support.
- `jsonschema>=4.23.0` — JSON/schema validation.
- `pyyaml>=6.0.2` — YAML configuration loading.
- `sqlite-utils>=3.36` — SQLite access utilities.

The repository also contains test/debug scripts importing or referencing `aiohttp`, `psutil`, and other packages not listed in the primary project dependencies. Those scripts may require a broader development environment than the package install alone.

### Frugalos execution and budget subsystem
The package structure identifies a split between execution and accounting:

- `runner.py` is the apparent job execution orchestration module.
- `ledger.py` is the apparent cost/usage ledger.
- `ledger_migration.py` handles ledger schema or storage migration.
- `policy.yaml` supplies policy configuration.
- `clarifier_prompt.md` supports prompt clarification.
- `prompts/` stores prompt assets.
- `local/` contains local execution/provider code.
- `oracle/` contains the alternative or remote execution/provider path.
- `cli.py` exposes the `frugal` command through `frugalos.cli:app`.

The observed metadata directly confirms the intended architecture: local execution is first-class, with a separate oracle path, while a ledger and migration module provide persistent budget/accounting support. The supplied evidence does not expose ledger table definitions, runner job schema, policy keys, or provider method signatures.

### Hermes subsystem
The repository includes a separate `hermes/` package with documentation and source subdirectories:

- `hermes/__init__.py`
- `hermes/analytics/`
- `hermes/CHANGELOG.md`
- `hermes/FUTURE_ROADMAP.md`
- `hermes/HERMES_README.md`
- `hermes/HERMES_TESTING_SUMMARY.md`
- `hermes/INTEGRATION_GUIDE.md`
- `hermes/LICENSE`
- `hermes/PROJECT_SUMMARY.md`
- `hermes/README.md`

The historical test scripts reference additional Hermes modules not present in the directory listing, including:
- `hermes.routing.router`
- `hermes.routing.session`

Those references demonstrate historical routing/session APIs, but because the files are not in the supplied tree, their current availability and behavior are not verified.

### Local-first routing
The observed Hermes tests exercise a `LocalFirstRouter` from `hermes.routing.router`. The intended behavior is:

1. Attempt a local model first.
2. Return a local result when local execution succeeds.
3. Use a model name, quality score, cost, response, and status in the result dictionary.
4. Maintain session state across tasks.
5. Track task count and associate each task with response, model, cost, and quality data.

`README.md` additionally describes:
- Four local/free models being attempted before cloud consideration.
- Transparent single-task and session cost reporting.
- A 0–10 quality score with a stated target threshold of 9/10.
- Session-aware routing.
- Real-time SQLite cost/session tracking.
- Retry behavior using exponential backoff and circuit breakers.
- Categorized errors and recovery.
- Telegram notifications for jobs/system events.

These are documented capabilities; the supplied source sample does not establish the complete implementation or current production wiring.

### Model characterization and optimization
Several root-level scripts implement or probe model-selection intelligence:

- `model_characterization_test.py`
  - Instantiates `ModelCharacterizer`.
  - Targets `llama3.2:3b`, `llama3.1:8b`, `gemma3:latest`, `qwen2.5-coder:7b`, and `deepseek-r1:8b`.
  - Uses Ollama at `http://localhost:11434`.
  - Defines weighted task categories including a `speed_test` category.
  - Measures response characteristics by task type.

- `model_optimizer_suite.py`
  - Defines `ModelPerformance` records.
  - Captures model, task category, success rate, response time, quality, tokens/second, reliability, resource efficiency, test count, and update time.
  - Uses asyncio/statistics/dataclasses/concurrency and SQLite.
  - Hashes values and stores optimization/performance results.

- `cost_optimization_tester.py`
- `comprehensive_auto_test_suite.py`
- `quick_cost_test.py`

These utilities support model benchmarking, quality/cost analysis, and provider behavior tests, but they are standalone scripts rather than declared package entry points.

### Remote provider and cost testing
`quick_cost_test.py` performs synchronous OpenRouter-compatible requests:

- Reads `OPENROUTER_API_KEY` from the environment.
- Sends an authorization bearer header to `https://openrouter.ai/api/v1/chat/completions`.
- Uses a configurable model ID, prompt, maximum token count, and temperature.
- Applies a 30-second request timeout.
- Measures elapsed time and records cost/performance data.

Other scripts such as `debug_cloud_test.py` and `cost_optimization_tester.py` indicate a remote/cloud comparison path, but their complete behavior was not included.

### Persistence and data artifacts
Observed database files include:

- `hermes.db`
- `cost_optimization_results.db`
- `model_performance.db`

The scripts and documentation indicate SQLite-backed tracking of:
- Costs.
- Sessions/tasks.
- Model quality and performance.
- Optimization results.
- Historical telemetry or analytics.

No SQL schema, table names, migration definitions, or row models are present in the supplied evidence. `frugalos/ledger.py` and `frugalos/ledger_migration.py` are the authoritative current ledger modules by location, but their schemas are not shown.

### Configuration and homelab contract
`homelab.yaml` defines a `homelab.project/v1` contract:

- Project ID/name: `frugalos` / `Frugalos`
- Repository: `https://github.com/Khamel83/frugalos`
- Kind: `service`
- Lifecycle: `development`
- Owner: `homelab`
- Monitoring state: `standby`
- Runtime unit: `frugalos`
- Production host/manager: unknown
- Health source: `homelab-api`
- Health checks: none
- Observation sink: `homelab-api:/observations`
- Evidence policy: sanitized
- Required/optional dependencies: none registered
- Secret broker consumer: `frugalos`
- Secret references: none registered
- Repair IDs: none
- Documentation index: `README.md`
- Intended operations documentation: `docs/OPERATIONS.md`

`docs/OPERATIONS.md` is referenced by the contract but is not present in the supplied directory tree.

### Documentation and specifications
The repository contains multiple overlapping specifications and summaries:

- `FINAL_SPEC.md`
- `MVP_SPEC.md`
- `HERMES_AUTONOMOUS_MODE_SPEC.md`
- `HERMES_BACKEND_AGNOSTIC_SPEC.md`
- `HERMES_COMPLETE_IMPLEMENTATION_SPEC.md`
- `HERMES_META_LEARNING_SPEC.md`
- `SMART_ROUTING_SYSTEM_SPEC.md`
- `FRUGALOS_PERSONAL_ASSISTANT_SPEC.md`
- `FRUGALOS_WEB_SPEC.md`
- `PROJECT_SUMMARY.md`
- `MVP_COMPLETE.md`
- `IMPLEMENTATION_PLAN_FINAL.md`
- `IMPLEMENTATION_TASKS.md`
- `TESTING_EXECUTION_SUMMARY.md`
- `HERMES_AUTONOMOUS_MODE_SPEC.md`
- `CLAUDE.md`
- `CONTEXT.md`
- `FRUGALOS_BOOTSTRAP.md`
- `OLLAMA_SETUP_CHECKLIST.md`

The commit history records an initial Hermes foundation followed by daily feature phases, advanced meta-learning, autonomous operation, backend management/orchestration, local-first routing, and prompt optimization. The most recent non-janitor commit adds a Homelab project contract; subsequent commits are documentation inventory updates.

### API routes and external services
No application API route definitions are included in the supplied source sample. The only externally observed service interfaces are:

- Local Ollama HTTP endpoint: `http://localhost:11434`.
- OpenRouter-compatible chat completions endpoint: `https://openrouter.ai/api/v1/chat/completions`.
- Homelab observation sink: `homelab-api:/observations`.
- Health source: `homelab-api`, with no checks currently configured.

Any Telegram integration described by `README.md` is not accompanied by a route, configuration, or source implementation in the supplied evidence.

## Canonical entry points
- `frugal` — installed console command mapped to `frugalos.cli:app`.
- `frugalos.cli` — primary user-facing CLI entry point.
- `frugalos.runner` — package-level job execution orchestration entry point.
- `frugalos.ledger` — package-level accounting/ledger entry point.
- `frugalos.ledger_migration` — ledger migration entry point.
- `frugalos.local` — local execution/provider subsystem.
- `frugalos.oracle` — alternate/remote execution/provider subsystem.
- `run_hermes.py` — root-level legacy Hermes runner.
- `hermes.routing.router:LocalFirstRouter` — historical/direct routing API used by root test scripts; current import availability is unverified.
- `model_characterization_test.py` — Ollama model characterization harness.
- `model_optimizer_suite.py` — SQLite-backed model optimization/performance harness.
- `cost_optimization_tester.py` — cost optimization experimentation.
- `quick_cost_test.py` — remote OpenRouter cost/performance probe.
- `debug_cloud_test.py` — cloud debugging utility.
- `comprehensive_auto_test_suite.py` — broad automated test utility.
- `homelab.yaml` — service deployment and ownership contract.
- `README.md` — current human-facing documentation index.
- `LLM-OVERVIEW.md` — derived architectural briefing, not an authoritative project instruction source.

### Verification guidance
Before changing behavior, run the narrowest relevant command or scenario. The repository does not show a declared pytest configuration or a canonical test command; use the relevant root harness explicitly where applicable, accounting for possible missing optional services, API keys, and historical Hermes imports:

- `python3 -m pytest` if tests are configured.
- `frugal` after an editable install.
- `python3 model_characterization_test.py` with Ollama available.
- `python3 quick_cost_test.py` with `OPENROUTER_API_KEY` set.
- `python3 run_hermes.py` only after verifying its current entry-point and dependency compatibility.

Do not infer deployment, health, or production availability from README claims; the supplied homelab status is development/standby with unknown production ownership.

<!-- janitor:brief-provenance
{"body_sha256": "ea541dd4455a9b69ea1e9715bd99636a5f1eda6e6b217e7b1b87617679d749f6", "default_branch": "main", "generated_at": "2026-10-04T12:32:16+00:00", "input_dirty": false, "input_hashes": {"LLM-OVERVIEW.md": "10a3b5d6cd062ad259efa4a3542af43d37dfc03713abf69acb2db4b62aa12d89", "README.md": "c8273560081b5171e9d997e8dc39c6ae55b1a1b756a62a535d178fe234e4faa6", "homelab.yaml": "2fdd90f61d1fed90220b43cd58ef35901659c43f3f70468f60958d1b20802cc2", "model_characterization_test.py": "14b6b8ec4b3fbd220a5197f0d69ca17cfb8174fbd3a329e570d5200781d14c59", "model_optimizer_suite.py": "fe0271e5070359fcfbb488b1a17c6b9cc7531e92e006ae727483444ad34c32f2", "pyproject.toml": "913e3b86f365b6f91f55f9b97d58e7d1c79916dba7352802018fbbf66c9a1cd9", "quick_cost_test.py": "609b60ab967cd7759c7b43c3ff05ee0cee8dd070132def79fb40e75fae7ecb84", "test_debug.py": "92658691f11f990364cdf2d642fac4b528aa7a0a34b0422796d268cbf91e6ceb", "test_hermes_complete.py": "bc64fe45d83c132e1afd0a8b9eea19700fec309f1cd1a2d87b5f70edb0e0701e", "test_routing_mvp.py": "4aba4bbf9c11132b61f5d33c7283a810db0e6a2e2026bbad8b3dc720738028c7"}, "lifecycle": "archived", "observed_default_branch_sha": "6591c78d66f904f9173c664945cc762efba8f202", "origin_repository": "Khamel83/frugalos", "prompt_sha256": "f067f5dd5fc28cdd54ebb41aa7414f5df4421d4c459ae17dabb5c967acadcf2d", "repository": "Khamel83/frugalos", "repository_id": "R_kgDOQG3gGg", "schema": "janitor.brief/v1", "source_observed_at": "2026-10-04T12:30:02+00:00", "source_sha": "9fa401c43a0ff492e223f7e672d9fe8188218812", "source_status": "local_commit", "visibility": "public"}
-->
