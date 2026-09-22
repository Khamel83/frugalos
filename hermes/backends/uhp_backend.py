"""HarnessRouter Unified Harness Protocol backend for Hermes.

The backend deliberately depends on a small injected client protocol.  The HTTP
client lives in ``uhp_client`` and can be replaced by a fake in unit tests.
"""

from __future__ import annotations

import inspect
import time
from dataclasses import dataclass, field
from typing import Any, Mapping, Optional

from ..local_execution import FrugalOSResult


class UHPBackendError(RuntimeError):
    """Base error for UHP execution failures."""


class UHPTaskRejectedError(UHPBackendError):
    """Raised internally when UHP refuses a task before execution."""


class UHPTaskFailedError(UHPBackendError):
    """Raised internally when UHP reports a terminal failure."""


@dataclass
class UHPExecutionResult(FrugalOSResult):
    """Hermes execution result with UHP lifecycle metadata."""

    session_id: Optional[str] = None
    response_id: Optional[str] = None
    backend_metadata: dict[str, Any] = field(default_factory=dict)

    @property
    def result(self) -> Any:
        """Alias used by dict-oriented Hermes callers."""
        return self.result_data

    @property
    def output(self) -> Any:
        """Alias used by response-oriented backend callers."""
        return self.result_data

    @property
    def metadata(self) -> dict[str, Any]:
        """Expose backend metadata under the conventional name."""
        return self.backend_metadata

    def get(self, key: str, default: Any = None) -> Any:
        """Provide the mapping-style access used by failover callers."""
        values = self.as_dict()
        return values.get(key, default)

    def __getitem__(self, key: str) -> Any:
        return self.as_dict()[key]

    def as_dict(self) -> dict[str, Any]:
        """Return the common Hermes result shape plus UHP fields."""
        return {
            "success": self.success,
            "job_id": self.job_id,
            "result": self.result_data,
            "result_data": self.result_data,
            "error": self.error_message,
            "error_message": self.error_message,
            "cost_cents": self.cost_cents,
            "execution_time_ms": self.execution_time_ms,
            "backend_used": self.backend_used,
            "model_used": self.model_used,
            "validation_passed": self.validation_passed,
            "consensus_score": self.consensus_score,
            "session_id": self.session_id,
            "response_id": self.response_id,
            "backend_metadata": self.backend_metadata,
            "metadata": self.backend_metadata,
        }


class UHPBackend:
    """Execute Hermes tasks through a HarnessRouter UHP client.

    The client is injected so this backend has no subprocess or live-service
    dependency.  It must provide ``create_session``, ``submit_task``, and one
    of ``wait_for_terminal`` or ``wait_for_result``.  The client may return
    strings, mappings, or response objects; terminal status is normalized here.
    """

    backend_id = "uhp"
    backend_name = "uhp"

    def __init__(
        self,
        client: Any = None,
        *,
        uhp_client: Any = None,
        harness_id: Optional[str] = None,
        default_metadata: Optional[Mapping[str, Any]] = None,
    ) -> None:
        if client is not None and uhp_client is not None:
            raise ValueError("Pass either client or uhp_client, not both")
        selected_client = client if client is not None else uhp_client
        self.client = selected_client if selected_client is not None else self._create_default_client()
        self.harness_id = harness_id
        self.default_metadata = dict(default_metadata or {})
        self.session_id: Optional[str] = None
        self.response_id: Optional[str] = None

    def execute(
        self,
        prompt: str,
        model_config: Optional[Mapping[str, Any]] = None,
        *,
        metadata: Optional[Mapping[str, Any]] = None,
        **task_metadata: Any,
    ) -> UHPExecutionResult:
        """Run one task and return a Hermes-compatible success/failure result."""
        started = time.monotonic()
        submitted_session_id: Optional[str] = None
        submitted_response_id: Optional[str] = None
        terminal: Any = None
        self.session_id = None
        self.response_id = None
        merged_metadata = dict(self.default_metadata)
        if model_config:
            merged_metadata.update(dict(model_config))
        if metadata:
            merged_metadata.update(dict(metadata))
        nested_metadata = task_metadata.pop("task_metadata", None)
        if nested_metadata:
            merged_metadata.update(dict(nested_metadata))
        nested_metadata = task_metadata.pop("metadata", None)
        if nested_metadata:
            merged_metadata.update(dict(nested_metadata))
        merged_metadata.update(task_metadata)
        if self.harness_id is not None:
            merged_metadata.setdefault("harness_id", self.harness_id)

        job_id = str(merged_metadata.get("job_id", ""))
        model_used = self._model_name(merged_metadata)

        try:
            session = self._create_session(merged_metadata)
            submitted_session_id = self._identifier(session, "session_id", "id")
            if not submitted_session_id:
                raise UHPBackendError("UHP session creation returned no session identifier")
            self.session_id = submitted_session_id

            submission = self._submit_task(submitted_session_id, prompt, merged_metadata)
            submitted_response_id = self._identifier(submission, "response_id", "id")
            self.response_id = submitted_response_id
            if self._is_rejected(submission):
                raise UHPTaskRejectedError(self._failure_message(submission, "UHP task rejected"))


            terminal = self._wait_for_terminal(submitted_session_id, submitted_response_id, submission)
            status = self._status(terminal)
            if self._is_failure_status(status):
                raise UHPTaskFailedError(self._failure_message(terminal, "UHP task failed"))
            if status and not self._is_success_status(status):
                raise UHPTaskFailedError(
                    self._failure_message(terminal, f"UHP task ended with status {status!r}")
                )

            result_data = self._result_data(terminal)
            elapsed = int((time.monotonic() - started) * 1000)
            backend_metadata = self._backend_metadata(
                submitted_session_id, submitted_response_id, terminal, merged_metadata
            )
            return UHPExecutionResult(
                success=True,
                job_id=job_id,
                result_data=result_data,
                execution_time_ms=elapsed,
                backend_used=self.backend_id,
                model_used=model_used,
                validation_passed=True,
                consensus_score=1.0,
                session_id=submitted_session_id,
                response_id=submitted_response_id,
                backend_metadata=backend_metadata,
            )
        except Exception as exc:
            elapsed = int((time.monotonic() - started) * 1000)
            session_id = submitted_session_id or self.session_id
            response_id = submitted_response_id or self.response_id
            return UHPExecutionResult(
                success=False,
                job_id=job_id,
                error_message=str(exc),
                execution_time_ms=elapsed,
                backend_used=self.backend_id,
                model_used=model_used,
                session_id=session_id,
                response_id=response_id,
                backend_metadata=self._backend_metadata(
                    session_id, response_id, terminal, merged_metadata
                ),
            )

    def run_idea(
        self,
        idea: str,
        job_id: int,
        context: Optional[str] = None,
        schema: Optional[str] = None,
        budget_cents: int = 0,
        project: Optional[str] = None,
        models: Optional[Mapping[str, Any]] = None,
        **metadata: Any,
    ) -> UHPExecutionResult:
        """Match the local engine entry point without invoking subprocesses."""
        task_metadata = dict(metadata)
        task_metadata.update(
            {
                "job_id": job_id,
                "context": context,
                "schema": schema,
                "budget_cents": budget_cents,
                "project": project,
                "models": models,
            }
        )
        return self.execute(idea, task_metadata)

    def get_available_models(self) -> list[Any]:
        """Return models exposed by the injected client when supported."""
        method = getattr(self.client, "get_available_models", None)
        return list(method()) if callable(method) else []

    def health_check(self) -> Any:
        """Delegate a non-task health check when the client provides one."""
        method = getattr(self.client, "health_check", None)
        return method() if callable(method) else False

    def cancel(
        self,
        session_id: Optional[str] = None,
        response_id: Optional[str] = None,
    ) -> Any:
        """Cancel the current UHP task when the client supports cancellation."""
        session_id = session_id or self.session_id
        response_id = response_id or self.response_id
        if not session_id:
            raise UHPBackendError("No UHP session is available to cancel")

        method = None
        for method_name in ("cancel_task", "cancel_response", "cancel"):
            candidate = getattr(self.client, method_name, None)
            if callable(candidate):
                method = candidate
                break
        if method is None:
            raise UHPBackendError("UHP client does not support task cancellation")

        return self._call_with_fallbacks(
            method,
            (
                (
                    (),
                    {
                        "session_id": session_id,
                        "response_id": response_id,
                    },
                ),
                ((session_id, response_id), {}),
                ((session_id,), {}),
                ((response_id,), {}),
            ),
        )

    def estimate_cost(self, prompt: str, model: Optional[str] = None) -> Any:
        """Delegate cost estimation, defaulting to the local zero-cost convention."""
        method = getattr(self.client, "estimate_cost", None)
        if callable(method):
            return method(prompt, model)
        return {"cost_cents": 0, "backend": self.backend_id}

    def _create_session(self, metadata: Mapping[str, Any]) -> Any:
        method = getattr(self.client, "create_session", None)
        if not callable(method):
            raise UHPBackendError("UHP client does not support session creation")
        return self._call_with_fallbacks(
            method,
            (((), {"metadata": dict(metadata)}), ((dict(metadata),), {}), ((), {})),
        )

    def _submit_task(
        self, session_id: str, prompt: str, metadata: Mapping[str, Any]
    ) -> Any:
        method = getattr(self.client, "submit_task", None)
        if not callable(method):
            raise UHPBackendError("UHP client does not support task submission")
        return self._call_with_fallbacks(
            method,
            (
                ((), {"session_id": session_id, "prompt": prompt, "metadata": dict(metadata)}),
                ((session_id, prompt, dict(metadata)), {}),
                ((session_id, {"prompt": prompt, "metadata": dict(metadata)}), {}),
                ((), {"session_id": session_id, "input": prompt, "metadata": dict(metadata)}),
            ),
        )

    def _wait_for_terminal(
        self, session_id: str, response_id: Optional[str], submission: Any
    ) -> Any:
        method = getattr(self.client, "wait_for_terminal", None)
        if not callable(method):
            method = getattr(self.client, "wait_for_result", None)
        if not callable(method):
            raise UHPBackendError("UHP client does not support terminal result waiting")
        candidates = [
            ((), {"session_id": session_id, "response_id": response_id}),
            ((session_id, response_id), {}),
            ((response_id,), {}),
            ((), {"session_id": session_id}),
            ((submission,), {}),
        ]
        return self._call_with_fallbacks(method, tuple(candidates))


    @staticmethod
    def _call_with_fallbacks(method: Any, candidates: tuple[tuple[tuple[Any, ...], dict[str, Any]], ...]) -> Any:
        """Invoke the first candidate matching the client's callable signature."""
        try:
            signature = inspect.signature(method)
        except (TypeError, ValueError):
            signature = None

        last_error: Optional[TypeError] = None
        for args, kwargs in candidates:
            if signature is not None:
                try:
                    signature.bind(*args, **kwargs)
                except TypeError as exc:
                    last_error = exc
                    continue
            return method(*args, **kwargs)
        if last_error is not None:
            raise last_error
        raise UHPBackendError("UHP client method could not be invoked")

    @staticmethod
    def _create_default_client() -> Any:
        try:
            from .uhp_client import UHPClient
        except ImportError as exc:
            raise UHPBackendError(
                "UHP client is unavailable; inject a UHP client or install hermes.backends.uhp_client"
            ) from exc
        return UHPClient()

    @staticmethod
    def _to_mapping(value: Any) -> Mapping[str, Any]:
        if isinstance(value, Mapping):
            return value
        if value is None:
            return {}
        if hasattr(value, "model_dump"):
            return value.model_dump()
        if hasattr(value, "__dict__"):
            return vars(value)
        return {}

    @classmethod
    def _identifier(cls, value: Any, *keys: str) -> Optional[str]:
        if isinstance(value, str):
            return value
        data = cls._to_mapping(value)
        for key in keys:
            identifier = data.get(key)
            if identifier is not None:
                return str(identifier)
        return None

    @classmethod
    def _status(cls, value: Any) -> str:
        data = cls._to_mapping(value)
        status = data.get("status") or data.get("state") or data.get("event") or data.get("type")
        return str(status).lower() if status is not None else ""

    @staticmethod
    def _is_success_status(status: str) -> bool:
        return any(token in status for token in ("completed", "complete", "succeeded", "success", "done"))

    @staticmethod
    def _is_failure_status(status: str) -> bool:
        return any(token in status for token in ("rejected", "failed", "failure", "error", "cancelled", "canceled"))

    @classmethod
    def _is_rejected(cls, value: Any) -> bool:
        if value is False:
            return True
        status = cls._status(value)
        return "reject" in status or cls._to_mapping(value).get("accepted") is False

    @classmethod
    def _failure_message(cls, value: Any, fallback: str) -> str:
        data = cls._to_mapping(value)
        error = data.get("error") or data.get("failure") or data.get("message")
        if isinstance(error, Mapping):
            error = error.get("message") or error.get("code") or error
        return str(error) if error else fallback

    @classmethod
    def _result_data(cls, value: Any) -> Any:
        data = cls._to_mapping(value)
        if not data:
            return value
        for key in ("result", "output", "output_text", "text", "data"):
            if key in data:
                return data[key]
        response = data.get("response")
        if response is not None:
            response_data = cls._to_mapping(response)
            for key in ("result", "output", "output_text", "text", "data"):
                if key in response_data:
                    return response_data[key]
        return value

    def _backend_metadata(
        self,
        session_id: Optional[str],
        response_id: Optional[str],
        terminal: Any,
        task_metadata: Mapping[str, Any],
    ) -> dict[str, Any]:
        result = {
            "backend": self.backend_id,
            "backend_used": self.backend_id,
            "session_id": session_id,
            "response_id": response_id,
            "task_metadata": dict(task_metadata),
        }
        if terminal is not None:
            result["terminal"] = terminal
        return result

    @staticmethod
    def _model_name(metadata: Mapping[str, Any]) -> Optional[str]:
        models = metadata.get("models")
        if isinstance(models, Mapping):
            return models.get("text") or models.get("code")
        return metadata.get("model") if isinstance(metadata.get("model"), str) else None


__all__ = [
    "UHPBackend",
    "UHPBackendError",
    "UHPExecutionResult",
    "UHPTaskFailedError",
    "UHPTaskRejectedError",
]
