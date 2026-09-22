# Agentic Copilot execution

FrugalOS keeps ordinary jobs local. Copilot is an explicit executor, selected with
`--executor copilot`; a configured Copilot backend never changes generic `frugal run`
routing.

## Installation and authentication

Copilot is an optional provider adapter. Install and authenticate the provider SDK
used by your adapter, then expose a factory using:

```bash
export FRUGAL_COPILOT_CLIENT=my_adapter:create_client
```

The factory must return an object implementing `plan(request)`, `complete(request,
actions)`, and optionally `cancel()`. The adapter receives a provider-neutral
`CopilotRequest`; SDK objects never appear in the CLI API. Authentication belongs to
the adapter and is not read or stored by FrugalOS.

Enable the capability in `frugalos/policy.yaml` (or use
`FRUGAL_ALLOW_COPILOT=1` for a controlled invocation):

```yaml
privacy:
  min_level: P1
  allow_full_context: true
agentic:
  copilot:
    enabled: true
    allow_remote: true
    min_budget_cents: 1
    privacy_level: P1
    allowed_tools: [read, edit]
    allowed_files: []
```

Remote execution must also be explicitly enabled:

```bash
export FRUGAL_ALLOW_REMOTE=1
```

## Running a job

The normal goal, context, schema, project, and budget inputs are unchanged. A
Copilot job additionally requires a workspace and at least one allowlisted file:

```bash
frugal run \
  --executor copilot \
  --project demo \
  --goal "Update the approved repository file" \
  --context task.txt \
  --schema result-schema.json \
  --budget-cents 5 \
  --workspace /path/to/repository \
  --tool edit \
  --allow-file src/approved.txt
```

`--tool` accepts a comma-separated list. Repeat `--allow-file` for multiple paths;
paths are relative to the workspace and may use shell-style wildcards. Every planned
edit is checked before any edit is applied. Paths outside the workspace, files not
on the allowlist, and tools not enabled by policy are rejected. A rejected plan is
cancelled and cannot produce a successful result.

Copilot requests are rejected before provider execution when any of these gates
fails:

- `--executor copilot` is not explicitly selected, or Copilot is not opted in.
- `FRUGAL_ALLOW_REMOTE` is not `1` or policy disables remote execution.
- The budget is below `min_budget_cents` (the default is one cent).
- The policy requires P0/local-only privacy or disallows full-context transmission.
- The workspace is missing or is not a directory.
- No allowlisted file is provided, or a requested tool is not allowed.

The final provider response is parsed as JSON when a schema is supplied and must
satisfy that schema. Successful jobs write the result and a `Copilot` receipt with
`ok_copilot`, `validated_schema` when applicable, and the requested budget. Failed
jobs write a failure receipt and return a non-zero CLI status; they never report
success.

## Cancellation

Policy gates reject before the provider is created. After provider creation, planning,
tool, or output failures call the adapter's optional `cancel()` hook. Adapters should
forward that hook to the provider's cancellation API and make it idempotent. A
terminal interrupt should be handled by the adapter or process supervisor using the
same cancellation operation.

Use `frugal run --help` for the complete CLI surface.
