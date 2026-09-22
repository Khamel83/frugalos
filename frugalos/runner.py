from __future__ import annotations

import hashlib
import json
import os
import time
from pathlib import Path
from typing import Any, Optional

import yaml

from .copilot_adapter import (
    CopilotError,
    CopilotResult,
    CostDataUnavailable,
    generate_once as generate_copilot_once,
)
from .ledger import Receipts
from .local.ollama_adapter import generate_once
from .oracle.update import load_routing_table
from .prompts import create_template_manager_from_config

from .validators.consensus import majority_vote
from .validators.schema import is_schema_valid


def _consensus_key(value: str) -> str:
    try:
        return json.dumps(json.loads(value), sort_keys=True, separators=(",", ":"))
    except Exception:
        return " ".join(value.split())


def _hash_sig(s: str) -> str:
    return hashlib.sha1(s.encode()).hexdigest()[:10]


def k_sample(prompt: str, model_cfg: dict, k: int) -> list[str]:
    return [
        generate_once(model_cfg["name"], prompt, temp=model_cfg.get("temp", 0.2))
        for _ in range(k)
    ]


def _copilot_config(policy: dict[str, Any], backend: str | None) -> dict[str, Any] | None:
    models = policy.get("models", {})
    routing = policy.get("routing", {}) or {}
    requested = (backend or routing.get("backend") or routing.get("provider") or "").lower()
    copilot_names = {"copilot", "github_copilot", "github-copilot"}
    if requested and requested not in copilot_names:
        return None
    candidates = [cfg for cfg in models.values()
                  if isinstance(cfg, dict) and cfg.get("provider") == "copilot"]
    named = [models.get(name) for name in ("Copilot", "copilot", "T2_copilot")]
    for cfg in named:
        if isinstance(cfg, dict) and cfg not in candidates:
            candidates.append(cfg)
    if requested in copilot_names:
        return next((cfg for cfg in candidates if cfg.get("provider", "copilot") == "copilot"),
                    candidates[0] if candidates else {"provider": "copilot", "name": "copilot"})
    for cfg in candidates:
        if cfg.get("enabled", True) is True:
            return cfg
    return None


def _privacy_block(policy: dict[str, Any], model_cfg: dict[str, Any], privacy_level: str | None) -> str | None:
    privacy = policy.get("privacy", {}) or {}
    if isinstance(privacy, str):
        level = (privacy_level or privacy).upper()
        privacy = {}
    else:
        level = (privacy_level or privacy.get("level") or privacy.get("job_level") or
                 privacy.get("min_level") or "").upper()
    if level == "P2":
        return "privacy_p2"
    if str(model_cfg.get("privacy", "")).upper() == "P2":
        return "model_privacy_p2"
    if privacy.get("remote_allowed") is False or privacy.get("allow_remote") is False:
        return "remote_prohibited"
    return None


def _write_receipt(rec: Receipts, outdir: Path) -> str:
    receipt_path = outdir / "receipt.json"
    receipt_path.write_text(json.dumps(rec.last(), indent=2))
    return str(receipt_path)


def _save_copilot_receipt(
    rec: Receipts,
    outdir: Path,
    result: CopilotResult | None,
    why: str,
    validation_outcome: str,
    validation_errors: list[str],
    consensus_votes: str,
    phase: str,
    sample_index: int,
    latency_s: float = 0.0,
    error: str = "",
    model_cfg: dict[str, Any] | None = None,
    template_version: str = "1.0",
) -> None:
    configured_model = str((model_cfg or {}).get("name", "copilot"))
    if result is None:
        rec.save(
            job_id=outdir.name,
            cost_cents=None,
            latency_s=latency_s,
            tier="Copilot",
            model_path=configured_model,
            why=why,
            template_version=template_version,
            validation_errors=error or ",".join(validation_errors),
            consensus_votes=consensus_votes,
            validation_outcome=validation_outcome,
            tool_edit_outcome="not_run",
            metadata={
                "model": configured_model,
                "phase": phase,
                "sample_index": sample_index,
                "cost_status": "unavailable",
            },
        )
        return
    metadata = dict(result.metadata)
    metadata.update({"phase": phase, "sample_index": sample_index, "cost_status": "reported"})
    rec.save(
        job_id=outdir.name,
        cost_cents=result.cost_cents,
        latency_s=latency_s,
        tier="Copilot",
        model_path=result.model,
        why=why,
        template_version=template_version,
        validation_errors=",".join(validation_errors),
        consensus_votes=consensus_votes,
        validation_outcome=validation_outcome,
        tool_edit_outcome=result.tool_edit_outcome,
        session_id=result.session_id or "",
        usage=result.usage,
        metadata=metadata,
    )


def _run_copilot(
    goal: str,
    project: str,
    context_path: Optional[str],
    schema_path: Optional[str],
    budget_cents: int,
    outdir: Path,
    policy: dict[str, Any],
    model_cfg: dict[str, Any],
    privacy_level: str | None,
    copilot_client: Any,
) -> dict:
    start = time.time()
    rec = Receipts(project)
    route_cfg = policy.get("routing", {})
    k = max(1, int(route_cfg.get("k_samples", 3)))
    threshold = float(route_cfg.get("consensus_threshold", 0.67))
    schema = None
    if schema_path:
        with open(schema_path, "r") as f:
            schema = json.load(f)

    blocked = _privacy_block(policy, model_cfg, privacy_level)
    if blocked:
        _save_copilot_receipt(
            rec, outdir, None, "remote_blocked", blocked, [blocked], "", "preflight", -1,
            model_cfg=model_cfg,
        )
        receipt_path = _write_receipt(rec, outdir)
        return {"summary": "copilot blocked", "artifact_path": "", "receipt_path": receipt_path}
    if int(budget_cents) <= 0:
        _save_copilot_receipt(
            rec, outdir, None, "budget_exhausted", "budget_exhausted", ["budget_exhausted"],
            "", "preflight", -1, model_cfg=model_cfg,
        )
        receipt_path = _write_receipt(rec, outdir)
        return {"summary": "copilot budget exhausted", "artifact_path": "", "receipt_path": receipt_path}

    template_manager = create_template_manager_from_config(yaml.safe_dump(policy))
    ctx = template_manager.load_context_from_path(context_path)
    prompt, template_version = template_manager.build_prompt(
        goal=goal, context=ctx, schema=schema, examples=None, use_cache=True
    )
    max_retries = int(route_cfg.get("max_retries_copilot", route_cfg.get("max_retries_T1", 1)))
    spent = 0
    all_receipts: list[tuple[CopilotResult | None, str, str, list[str], str, str, int]] = []

    def collect(batch_prompt: str, phase: str) -> tuple[list[CopilotResult], bool, bool]:
        nonlocal spent
        results: list[CopilotResult] = []
        budget_hit = False
        cost_unavailable = False
        for index in range(k):
            if spent >= int(budget_cents):
                budget_hit = True
                break
            try:
                result = generate_copilot_once(batch_prompt, model_cfg, client=copilot_client)
            except CostDataUnavailable as exc:
                cost_unavailable = True
                all_receipts.append((None, "cost_unavailable", str(exc), ["cost_unavailable"], phase, "", index))
                break
            except CopilotError as exc:
                all_receipts.append((None, "backend_error", str(exc), ["backend_error"], phase, "", index))
                break
            except Exception as exc:
                all_receipts.append((None, "backend_error", str(exc), ["backend_error"], phase, "", index))
                break
            spent += result.cost_cents
            results.append(result)
            if spent >= int(budget_cents):
                budget_hit = True
                break
        return results, budget_hit, cost_unavailable

    def evaluate(results: list[CopilotResult], budget_hit: bool, cost_unavailable: bool) -> tuple[str, float, list[str], str]:
        errors: list[str] = []
        winner = ""
        agreement = 0.0
        if results:
            winner, agreement = majority_vote([result.text for result in results], threshold=threshold)
        if len(results) < k:
            if budget_hit:
                errors.append("budget_exhausted")
            elif not cost_unavailable:
                errors.append("backend_error")
        if schema and not is_schema_valid(winner, schema):
            errors.append("schema_invalid")
        if agreement < threshold:
            errors.append("low_consensus")
        if cost_unavailable:
            errors.append("cost_unavailable")
        votes = json.dumps([sum(_consensus_key(result.text) == _consensus_key(winner)
                                for result in results)] if results else [])
        return winner, agreement, list(dict.fromkeys(errors)), votes

    winner = ""
    agreement = 0.0
    errors = ["backend_error"]
    votes = "[]"
    successful_phase = ""
    for retry in range(max_retries + 1):
        phase = "initial" if retry == 0 else f"retry_{retry}"
        batch, budget_hit, cost_unavailable = collect(prompt if retry == 0 else prompt[:3000], phase)
        winner, agreement, errors, votes = evaluate(batch, budget_hit, cost_unavailable)
        all_receipts.extend((result, "ok" if not errors else "failed", "", errors, phase, votes, index)
                            for index, result in enumerate(batch))
        if not errors:
            successful_phase = phase
            break
        if budget_hit or cost_unavailable:
            break

    if not all_receipts:
        all_receipts.append((None, "failed", "no_attempt", errors, "initial", votes, -1))
    for result, outcome, error, result_errors, phase, result_votes, index in all_receipts:
        entry_errors = result_errors or ([error] if error else [])
        entry_outcome = "success" if outcome == "ok" else (",".join(entry_errors) or outcome)
        _save_copilot_receipt(
            rec, outdir, result, "copilot_ok" if outcome == "ok" else "copilot_failed",
            entry_outcome, entry_errors, result_votes or votes,
            phase, index, latency_s=time.time() - start, error=error,
            model_cfg=model_cfg, template_version=template_version,
        )
    receipt_path = _write_receipt(rec, outdir)
    latency = round(time.time() - start, 2)
    if not errors:
        artifact_path = outdir / "result.txt"
        artifact_path.write_text(winner)
        return {"summary": "copilot success", "artifact_path": str(artifact_path), "receipt_path": receipt_path,
                "latency_s": latency, "template_version": template_version, "consensus": agreement,
                "phase": successful_phase}

    artifact_path = outdir / "result.txt"
    artifact_path.write_text(winner or "Copilot did not produce an acceptable result.")
    return {"summary": "copilot failed", "artifact_path": str(artifact_path), "receipt_path": receipt_path,
            "latency_s": latency, "template_version": template_version, "consensus": agreement,
            "errors": errors}


def run_job(goal: str, project: str, context_path: Optional[str], schema_path: Optional[str],
            budget_cents: int, outdir: Path, policy_yaml: str, backend: str | None = None,
            privacy_level: str | None = None, copilot_client: Any = None) -> dict:
    outdir.mkdir(parents=True, exist_ok=True)
    start = time.time()
    policy = yaml.safe_load(policy_yaml)
    copilot_cfg = _copilot_config(policy, backend)
    if copilot_cfg is not None:
        return _run_copilot(goal, project, context_path, schema_path, budget_cents, outdir,
                            policy, copilot_cfg, privacy_level, copilot_client)

    route_cfg = policy["routing"]
    k = int(route_cfg.get("k_samples", 3))
    threshold = float(route_cfg.get("consensus_threshold", 0.67))
    schema = None
    if schema_path:
        with open(schema_path, "r") as f:
            schema = json.load(f)
    template_manager = create_template_manager_from_config(policy_yaml)
    ctx = template_manager.load_context_from_path(context_path)
    prompt, template_version = template_manager.build_prompt(
        goal=goal, context=ctx, schema=schema, examples=None, use_cache=True
    )
    m1 = policy["models"]["T1_text"]
    outs = k_sample(prompt, m1, k)
    winner, agree = majority_vote(outs, threshold=threshold)
    validation_errors = []
    consensus_votes = json.dumps([outs.count(winner)] + [outs.count(x) for x in set(outs) if x != winner])
    if schema and not is_schema_valid(winner, schema):
        validation_errors.append("schema_invalid")
    if agree < threshold:
        validation_errors.append("low_consensus")
    if not validation_errors:
        artifact_path = outdir / "result.txt"
        artifact_path.write_text(winner)
        rec = Receipts(project)
        rec.save(job_id=outdir.name, cost_cents=0, latency_s=round(time.time()-start, 2),
                 tier="T1", model_path=m1["name"], why="ok_local", template_version=template_version,
                 validation_errors="", consensus_votes=consensus_votes, validation_outcome="success")
        return {"summary": "local success", "artifact_path": str(artifact_path),
                "receipt_path": _write_receipt(rec, outdir)}

    prompt2 = prompt[:3000]
    outs2 = k_sample(prompt2, m1, k)
    winner2, agree2 = majority_vote(outs2, threshold=threshold)
    retry_validation_errors = []
    retry_consensus_votes = json.dumps([outs2.count(winner2)] + [outs2.count(x) for x in set(outs2) if x != winner2])
    if schema and not is_schema_valid(winner2, schema):
        retry_validation_errors.append("schema_invalid")
    if agree2 < threshold:
        retry_validation_errors.append("low_consensus")
    if not retry_validation_errors:
        artifact_path = outdir / "result.txt"
        artifact_path.write_text(winner2)
        rec = Receipts(project)
        rec.save(job_id=outdir.name, cost_cents=0, latency_s=round(time.time()-start, 2),
                 tier="T1", model_path=m1["name"], why="retry_ok", template_version=template_version,
                 validation_errors="", consensus_votes=retry_consensus_votes, validation_outcome="success")
        rec.save_successful_example(job_id=outdir.name, goal=goal, context=ctx, output=winner2,
                                    schema_path=schema_path or "", quality_score=agree2,
                                    consensus_agreement=agree2)
        return {"summary": "local retry success", "artifact_path": str(artifact_path),
                "receipt_path": _write_receipt(rec, outdir)}

    reasons = list(dict.fromkeys(validation_errors + retry_validation_errors))
    if int(budget_cents) > 0 and os.getenv("FRUGAL_ALLOW_REMOTE", "0") == "1":
        tbl = load_routing_table()
        suggestion = next((f"TRY_FREE:{m['id']}" for m in tbl.get("models", [])
                           if m.get("price_in", 0) == 0 and m.get("privacy", "P2") in ("P0", "P1")),
                          "NEED_PAID")
        artifact_path = outdir / "result.txt"
        artifact_path.write_text(winner2 if winner2 else outs2[0])
        rec = Receipts(project)
        rec.save(job_id=outdir.name, cost_cents=0, latency_s=round(time.time()-start, 2),
                 tier="T1→T2?", model_path=suggestion, why="escalation_suggested",
                 validation_errors=",".join(reasons), validation_outcome=",".join(reasons))
        return {"summary": "suggest escalation", "artifact_path": str(artifact_path),
                "receipt_path": _write_receipt(rec, outdir)}

    artifact_path = outdir / "result.txt"
    artifact_path.write_text(winner2 if winner2 else outs2[0])
    rec = Receipts(project)
    rec.save(job_id=outdir.name, cost_cents=0, latency_s=round(time.time()-start, 2),
             tier="T1", model_path=m1["name"], why="local_limit:" + ",".join(reasons),
             validation_errors=",".join(reasons), validation_outcome=",".join(reasons))
    return {"summary": "local limit reached", "artifact_path": str(artifact_path),
            "receipt_path": _write_receipt(rec, outdir)}
