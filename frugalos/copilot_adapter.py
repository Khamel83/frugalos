from __future__ import annotations

import importlib
import math
from dataclasses import dataclass, field
from typing import Any, Mapping


class CopilotError(RuntimeError):
    """Base error for Copilot invocation and result normalization."""


class CopilotUnavailable(CopilotError):
    """Raised when no Copilot SDK client is configured."""


class CostDataUnavailable(CopilotError):
    """Raised when a Copilot response has no usable cost information."""


@dataclass(frozen=True)
class CopilotResult:
    text: str
    model: str
    session_id: str | None
    cost_cents: int
    usage: dict[str, int] = field(default_factory=dict)
    tool_edit_outcome: str = "not_requested"
    metadata: dict[str, Any] = field(default_factory=dict)


def _value(value: Any, *names: str, default: Any = None) -> Any:
    if isinstance(value, Mapping):
        for name in names:
            if name in value:
                return value[name]
    for name in names:
        if hasattr(value, name):
            return getattr(value, name)
    return default


def _text(raw: Any) -> str:
    value = _value(raw, "text", "content", "output", "response")
    if value is not None:
        return str(value).strip()
    choices = _value(raw, "choices", default=[])
    if choices:
        choice = choices[0]
        message = _value(choice, "message", default=choice)
        value = _value(message, "content", "text", default="")
        return str(value).strip()
    raise CopilotError("Copilot response did not contain text")


def _usage(raw: Any) -> dict[str, int]:
    usage = _value(raw, "usage", "token_usage", default=None)
    if usage is None:
        return {}
    result: dict[str, int] = {}
    for output_name, names in (
        ("input_tokens", ("input_tokens", "prompt_tokens", "input")),
        ("output_tokens", ("output_tokens", "completion_tokens", "output")),
    ):
        value = _value(usage, *names, default=None)
        if value is None:
            continue
        try:
            result[output_name] = int(value)
        except (TypeError, ValueError) as exc:
            raise CostDataUnavailable("Copilot usage metadata is not numeric") from exc
    total = _value(usage, "total_tokens", "total", default=None)
    if total is not None:
        try:
            result["total_tokens"] = int(total)
        except (TypeError, ValueError) as exc:
            raise CostDataUnavailable("Copilot usage metadata is not numeric") from exc
    return result


def _cost_value(raw: Any, *names: str) -> Any:
    value = _value(raw, *names, default=None)
    if value is not None:
        return value
    metadata = _value(raw, "metadata", default={}) or {}
    value = _value(metadata, *names, default=None)
    if value is not None:
        return value
    usage = _value(raw, "usage", "token_usage", default={}) or {}
    return _value(usage, *names, default=None)


def _cost_source(raw: Any) -> str:
    if any(_cost_value(raw, name) is not None for name in (
        "cost_cents", "total_cost_cents", "cost_usd", "total_cost_usd", "cost",
    )):
        return "sdk"
    return "policy"


def _rate(model_cfg: Mapping[str, Any], *names: str) -> float | None:
    pricing = model_cfg.get("pricing", {}) or model_cfg.get("cost", {}) or {}
    for source in (model_cfg, pricing):
        for name in names:
            value = source.get(name) if isinstance(source, Mapping) else None
            if value is not None:
                try:
                    parsed = float(value)
                except (TypeError, ValueError) as exc:
                    raise CostDataUnavailable("Copilot policy contains invalid token rates") from exc
                if not math.isfinite(parsed):
                    raise CostDataUnavailable("Copilot policy contains invalid token rates")
                return parsed
    return None

def _cost_cents(raw: Any, usage: Mapping[str, int], model_cfg: Mapping[str, Any]) -> int:
    explicit = _cost_value(raw, "cost_cents", "total_cost_cents")
    if explicit is not None:
        try:
            value = float(explicit)
            if not math.isfinite(value) or value < 0:
                raise ValueError
            return int(math.ceil(value))
        except (TypeError, ValueError) as exc:
            raise CostDataUnavailable("Copilot response contained invalid cost data") from exc
    usd = _cost_value(raw, "cost_usd", "total_cost_usd", "cost")
    if usd is not None:
        try:
            value = float(usd)
            if not math.isfinite(value) or value < 0:
                raise ValueError
            return int(math.ceil(value * 100))
        except (TypeError, ValueError) as exc:
            raise CostDataUnavailable("Copilot response contained invalid cost data") from exc

    input_rate = _rate(
        model_cfg,
        "input_cents_per_1k_tokens",
        "input_rate_cents_per_1k_tokens",
        "input_cost_per_1k_tokens",
        "price_per_1k_input_tokens",
        "price_in_cents_per_1k_tokens",
        "price_in",
    )
    output_rate = _rate(
        model_cfg,
        "output_cents_per_1k_tokens",
        "output_rate_cents_per_1k_tokens",
        "output_cost_per_1k_tokens",
        "price_per_1k_output_tokens",
        "price_out_cents_per_1k_tokens",
        "price_out",
    )
    if input_rate is None or output_rate is None:
        raise CostDataUnavailable("Copilot response omitted cost and policy has no complete token rates")
    if "input_tokens" not in usage or "output_tokens" not in usage:
        raise CostDataUnavailable("Copilot response omitted usage needed for policy pricing")
    if input_rate < 0 or output_rate < 0:
        raise CostDataUnavailable("Copilot policy contains invalid token rates")
    total = (usage["input_tokens"] * input_rate + usage["output_tokens"] * output_rate) / 1000
    return int(math.ceil(total))



def normalize_result(raw: Any, model_cfg: Mapping[str, Any]) -> CopilotResult:
    """Convert SDK-specific responses into the runner's backend-neutral result."""
    usage = _usage(raw)
    model = str(_value(raw, "model", "model_id", default=model_cfg.get("name", "copilot")))
    session = _value(raw, "session_id", "session", "conversation_id", default=None)
    tool_outcome = _value(
        raw,
        "tool_edit_outcome",
        "tool_edits",
        "edit_outcome",
        default="not_requested",
    )
    if isinstance(tool_outcome, (dict, list)):
        tool_outcome = str(tool_outcome)
    metadata = _value(raw, "metadata", default={}) or {}
    if not isinstance(metadata, dict):
        metadata = {"raw_metadata": str(metadata)}
    metadata = dict(metadata)
    metadata.setdefault("cost_source", _cost_source(raw))
    return CopilotResult(
        text=_text(raw),
        model=model,
        session_id=None if session is None else str(session),
        cost_cents=_cost_cents(raw, usage, model_cfg),
        usage=usage,
        tool_edit_outcome=str(tool_outcome),
        metadata=metadata,
    )


def _default_client() -> Any:
    for module_name in ("github_copilot_sdk", "copilot_sdk", "github_copilot"):
        try:
            return importlib.import_module(module_name)
        except ImportError:
            continue
    raise CopilotUnavailable("No Copilot SDK client is installed or configured")


def _invoke(client: Any, prompt: str, model_cfg: Mapping[str, Any]) -> Any:
    if callable(client):
        return client(prompt=prompt, model=model_cfg.get("name"), temperature=model_cfg.get("temp", 0.2))
    for name in ("generate", "complete", "run"):
        method = getattr(client, name, None)
        if callable(method):
            try:
                return method(prompt=prompt, model=model_cfg.get("name"), temperature=model_cfg.get("temp", 0.2))
            except TypeError:
                return method(prompt)
    chat = getattr(client, "chat", None)
    completions = getattr(chat, "completions", None)
    create = getattr(completions, "create", None)
    if callable(create):
        return create(
            model=model_cfg.get("name"),
            messages=[{"role": "user", "content": prompt}],
            temperature=model_cfg.get("temp", 0.2),
        )
    raise CopilotUnavailable("Configured Copilot client has no supported invocation method")


def generate_once(prompt: str, model_cfg: Mapping[str, Any], client: Any = None) -> CopilotResult:
    configured_client = client if client is not None else model_cfg.get("client")
    raw = _invoke(configured_client or _default_client(), prompt, model_cfg)
    result = raw if isinstance(raw, CopilotResult) else normalize_result(raw, model_cfg)
    if result.cost_cents is None or result.cost_cents < 0:
        raise CostDataUnavailable("Copilot result has no valid non-negative cost")
    return result
