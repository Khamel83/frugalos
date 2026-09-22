from __future__ import annotations

import importlib
import json
import os
import time
from dataclasses import dataclass
from fnmatch import fnmatch
from pathlib import Path
from typing import Any, Iterable, Mapping, Protocol

from .ledger import Receipts
from .validators.schema import is_schema_valid


class CopilotError(RuntimeError):
    """Base error for rejected or failed Copilot jobs."""


class CopilotPolicyError(CopilotError):
    """Raised before or during execution when a policy is violated."""


@dataclass(frozen=True)
class CopilotAction:
    """A planned filesystem action returned by a Copilot client."""

    tool: str
    path: str
    content: str | None = None


@dataclass(frozen=True)
class CopilotRequest:
    goal: str
    context: str
    schema: dict[str, Any] | None
    workspace: Path
    tools: tuple[str, ...]


class CopilotClient(Protocol):
    """Small provider-neutral surface implemented by a Copilot adapter.

    The CLI never accepts this object. Tests and integrations inject it into
    ``CopilotExecutor`` so the optional provider SDK remains an internal detail.
    """

    def plan(self, request: CopilotRequest) -> Iterable[CopilotAction | Mapping[str, Any]]: ...

    def complete(self, request: CopilotRequest, actions: list[CopilotAction]) -> str | Mapping[str, Any]: ...

    def cancel(self) -> None: ...


def _copilot_config(policy: Mapping[str, Any]) -> Mapping[str, Any]:
    agentic = policy.get("agentic", {})
    if not isinstance(agentic, Mapping):
        return {}
    copilot = agentic.get("copilot", {})
    return copilot if isinstance(copilot, Mapping) else {}

def validate_copilot_settings(
    policy: Mapping[str, Any],
    *,
    budget_cents: int,
    workspace: str | Path | None,
    tools: Iterable[str],
    allow_files: Iterable[str],
) -> tuple[Path, tuple[str, ...], tuple[str, ...]]:
    """Validate all policy gates before a remote Copilot call is made."""

    cfg = _copilot_config(policy)
    agentic = policy.get("agentic", {})
    if not isinstance(agentic, Mapping):
        agentic = {}
    if not (
        cfg.get("enabled", False)
        or agentic.get("enabled", False)
        or os.getenv("FRUGAL_ALLOW_COPILOT") == "1"
    ):
        raise CopilotPolicyError(
            "Copilot is disabled; set agentic.copilot.enabled=true or FRUGAL_ALLOW_COPILOT=1"
        )

    remote = policy.get("remote", {})
    routing = policy.get("routing", {})
    remote_policy_disabled = (
        isinstance(remote, Mapping) and remote.get("enabled") is False
    ) or (isinstance(routing, Mapping) and routing.get("allow_remote") is False)
    if (
        os.getenv("FRUGAL_ALLOW_REMOTE") != "1"
        or cfg.get("allow_remote", True) is False
        or remote_policy_disabled
    ):
        raise CopilotPolicyError("Copilot requires remote execution (FRUGAL_ALLOW_REMOTE=1)")

    budgets = policy.get("budgets", {})
    policy_minimum = budgets.get("min_remote_cent", 1) if isinstance(budgets, Mapping) else 1
    minimum_budget = max(int(cfg.get("min_budget_cents", 1)), int(policy_minimum))
    if int(budget_cents) < minimum_budget:
        raise CopilotPolicyError(f"Copilot requires at least {minimum_budget} budget cent(s)")
    privacy = policy.get("privacy", {})
    if not isinstance(privacy, Mapping):
        privacy = {}
    if (
        privacy.get("allow_copilot", True) is False
        or privacy.get("min_level", "P0") == "P0"
        or not privacy.get("allow_full_context", False)
    ):
        raise CopilotPolicyError("privacy policy forbids transmitting full context to Copilot")
    if str(cfg.get("privacy_level", "P1")) == "P0":
        raise CopilotPolicyError("Copilot is configured with a local-only privacy level")

    if workspace is None:
        raise CopilotPolicyError("--workspace is required for Copilot execution")
    workspace_path = Path(workspace).expanduser().resolve()
    if not workspace_path.is_dir():
        raise CopilotPolicyError(f"Copilot workspace is not a directory: {workspace_path}")

    requested_tools = tuple(dict.fromkeys(t.strip() for t in tools if t.strip()))
    configured_tools = tuple(cfg.get("allowed_tools", ("read", "edit")))
    if not requested_tools:
        requested_tools = configured_tools
    unknown_tools = sorted(set(requested_tools) - set(configured_tools))
    if unknown_tools:
        raise CopilotPolicyError(f"Copilot tools are not allowed: {', '.join(unknown_tools)}")

    configured_files = tuple(str(p) for p in cfg.get("allowed_files", ()))
    requested_files = tuple(dict.fromkeys(p.strip() for p in allow_files if p.strip()))
    if not requested_files:
        requested_files = configured_files
    if not requested_files:
        raise CopilotPolicyError("Copilot requires at least one allowlisted file")
    return workspace_path, requested_tools, requested_files


def _context_text(context_path: str | None) -> str:
    if not context_path:
        return ""
    path = Path(context_path)
    if path.is_file():
        return path.read_text()
    if path.is_dir():
        parts: list[str] = []
        for child in sorted(p for p in path.rglob("*") if p.is_file()):
            parts.append(f"--- {child.relative_to(path)} ---\n{child.read_text()}")
        return "\n".join(parts)
    raise CopilotPolicyError(f"context path does not exist: {path}")


def _normalise_action(raw: CopilotAction | Mapping[str, Any]) -> CopilotAction:
    if isinstance(raw, CopilotAction):
        return raw
    if not isinstance(raw, Mapping):
        raise CopilotPolicyError("Copilot returned an invalid planned action")
    try:
        return CopilotAction(
            tool=str(raw["tool"]),
            path=str(raw["path"]),
            content=None if raw.get("content") is None else str(raw["content"]),
        )
    except KeyError as exc:
        raise CopilotPolicyError(f"Copilot action is missing {exc.args[0]}") from exc


def _allowed_path(workspace: Path, relative_path: str, allow_files: tuple[str, ...]) -> Path:
    candidate = (workspace / relative_path).resolve()
    try:
        candidate.relative_to(workspace)
    except ValueError as exc:
        raise CopilotPolicyError(f"Copilot path escapes workspace: {relative_path}") from exc
    rel = candidate.relative_to(workspace).as_posix()
    if not any(fnmatch(rel, pattern) for pattern in allow_files):
        raise CopilotPolicyError(f"Copilot path is not allowlisted: {relative_path}")
    return candidate


def _apply_actions(
    workspace: Path,
    actions: list[CopilotAction],
    tools: tuple[str, ...],
    allow_files: tuple[str, ...],
) -> None:
    checked: list[tuple[CopilotAction, Path]] = []
    for action in actions:
        if action.tool not in tools:
            raise CopilotPolicyError(f"Copilot tool is not allowed: {action.tool}")
        if action.tool == "read":
            checked.append((action, _allowed_path(workspace, action.path, allow_files)))
            continue
        if action.tool != "edit":
            raise CopilotPolicyError(f"Copilot tool has no local implementation: {action.tool}")
        if action.content is None:
            raise CopilotPolicyError("Copilot edit action requires content")
        checked.append((action, _allowed_path(workspace, action.path, allow_files)))

    # Validate every action first so an out-of-scope action cannot leave a
    # partially applied successful-looking job behind.
    for action, path in checked:
        if action.tool == "edit":
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(action.content)


def create_copilot_client() -> CopilotClient:
    """Load a provider adapter from ``FRUGAL_COPILOT_CLIENT=module:factory``."""

    target = os.getenv("FRUGAL_COPILOT_CLIENT")
    if not target or ":" not in target:
        raise CopilotError(
            "Copilot adapter is not configured; install/authenticate a provider adapter "
            "and set FRUGAL_COPILOT_CLIENT=module:factory"
        )
    module_name, factory_name = target.split(":", 1)
    factory = getattr(importlib.import_module(module_name), factory_name)
    client = factory()
    if not hasattr(client, "plan") or not hasattr(client, "complete"):
        raise CopilotError("Copilot adapter must implement plan() and complete()")
    return client


class CopilotExecutor:
    def __init__(self, client: CopilotClient):
        self.client = client

    def execute(
        self,
        *,
        goal: str,
        context_path: str | None,
        schema: dict[str, Any] | None,
        workspace: Path,
        tools: tuple[str, ...],
        allow_files: tuple[str, ...],
    ) -> str:
        request = CopilotRequest(goal, _context_text(context_path), schema, workspace, tools)
        try:
            planned = [_normalise_action(action) for action in self.client.plan(request)]
            _apply_actions(workspace, planned, tools, allow_files)
            output = self.client.complete(request, planned)
            result = json.dumps(output) if isinstance(output, Mapping) else str(output)
            if schema is not None and not is_schema_valid(result, schema):
                raise CopilotPolicyError("Copilot returned JSON that does not match the requested schema")
            return result
        except Exception:
            cancel = getattr(self.client, "cancel", None)
            if cancel:
                try:
                    cancel()
                except Exception:
                    # Preserve the policy/provider failure that triggered cancellation.
                    pass
            raise


def run_copilot_job(
    *,
    goal: str,
    project: str,
    context_path: str | None,
    schema_path: str | None,
    budget_cents: int,
    outdir: Path,
    policy_yaml: str,
    workspace: str | Path | None,
    tools: Iterable[str],
    allow_files: Iterable[str],
    client: CopilotClient | None = None,
) -> dict[str, str]:
    import yaml

    start = time.time()
    outdir.mkdir(parents=True, exist_ok=True)
    schema: dict[str, Any] | None = None
    try:
        policy = yaml.safe_load(policy_yaml) or {}
        workspace_path, selected_tools, selected_files = validate_copilot_settings(
            policy,
            budget_cents=budget_cents,
            workspace=workspace,
            tools=tools,
            allow_files=allow_files,
        )
        if schema_path:
            schema = json.loads(Path(schema_path).read_text())
        executor = CopilotExecutor(client or create_copilot_client())
        result = executor.execute(
            goal=goal,
            context_path=context_path,
            schema=schema,
            workspace=workspace_path,
            tools=selected_tools,
            allow_files=selected_files,
        )
    except Exception as exc:
        artifact_path = outdir / "result.txt"
        artifact_path.write_text(str(exc))
        rec = Receipts(project)
        rec.save(
            job_id=outdir.name,
            cost_cents=0,
            latency_s=round(time.time() - start, 2),
            tier="Copilot",
            model_path="copilot",
            why=f"copilot_failed:{exc}",
            validation_errors=str(exc),
        )
        receipt_path = outdir / "receipt.json"
        receipt_path.write_text(json.dumps(rec.last(), indent=2))
        if isinstance(exc, CopilotError):
            raise
        raise CopilotError(str(exc)) from exc

    artifact_path = outdir / "result.txt"
    artifact_path.write_text(result)
    rec = Receipts(project)
    rec.save(
        job_id=outdir.name,
        cost_cents=int(budget_cents),
        latency_s=round(time.time() - start, 2),
        tier="Copilot",
        model_path="copilot",
        why="ok_copilot",
        validation_errors="",
        consensus_votes="validated_schema" if schema else "",
    )
    receipt_path = outdir / "receipt.json"
    receipt_path.write_text(json.dumps(rec.last(), indent=2))
    return {"summary": "copilot success", "artifact_path": str(artifact_path), "receipt_path": str(receipt_path)}
