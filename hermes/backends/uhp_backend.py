"""HarnessRouter client used by Hermes' explicit UHP execution backend."""

from dataclasses import dataclass
import json
import logging
from typing import Any, Dict, Iterator, Mapping, Optional
from urllib.parse import urljoin

import requests

logger = logging.getLogger(__name__)


class UHPConfigurationError(ValueError):
    """Raised when explicitly selected UHP configuration is unusable."""


@dataclass
class UHPTaskResult:
    """Normalized result returned by HarnessRouter for one task."""

    success: bool
    result_data: Any = None
    error_message: Optional[str] = None
    model_used: Optional[str] = None
    execution_time_ms: int = 0
    session_id: Optional[str] = None
    task_id: Optional[str] = None


class UHPBackend:
    """Small synchronous client for the HarnessRouter UHP HTTP API."""

    def __init__(
        self,
        config: Mapping[str, Any],
        transport: Optional[Any] = None,
    ):
        self.config = dict(config or {})
        self.base_url = self._setting("base_url", "endpoint", "url")
        self.harness = self._setting("harness", "harness_name")
        self.api_key = self._setting("api_key", "token")
        self.timeout = self.config.get("timeout", 300)
        self.transport = transport or requests.Session()
        self._tasks: Dict[str, Dict[str, str]] = {}
        self.validate_configuration()

    def _setting(self, *names: str) -> Any:
        for name in names:
            value = self.config.get(name)
            if value is not None and str(value).strip():
                return value
        return None

    def validate_configuration(self) -> None:
        """Validate all settings needed before a task can be submitted."""
        missing = []
        if not self.base_url:
            missing.append("backends.uhp.base_url")
        if not self.harness:
            missing.append("backends.uhp.harness")
        if missing:
            raise UHPConfigurationError(
                "UHP backend is selected but required settings are missing: "
                + ", ".join(missing)
                + ". Set them in hermes/config.yaml or with "
                "UHP_BASE_URL and UHP_HARNESS."
            )

        if not isinstance(self.base_url, str) or not self.base_url.startswith(("http://", "https://")):
            raise UHPConfigurationError(
                "Invalid UHP base_url. Set backends.uhp.base_url to an http:// or https:// "
                "HarnessRouter URL."
            )
        try:
            self.timeout = float(self.timeout)
        except (TypeError, ValueError):
            raise UHPConfigurationError(
                "Invalid UHP timeout. Set backends.uhp.timeout to a positive number of seconds."
            ) from None
        if self.timeout <= 0:
            raise UHPConfigurationError(
                "Invalid UHP timeout. Set backends.uhp.timeout to a positive number of seconds."
            )

        self.base_url = self.base_url.rstrip("/") + "/"

    def _headers(self) -> Dict[str, str]:
        headers = {"Accept": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        return headers

    def _request(self, method: str, path: str, **kwargs: Any) -> Any:
        url = urljoin(self.base_url, path.lstrip("/"))
        headers = self._headers()
        headers.update(kwargs.pop("headers", {}))
        stream = kwargs.get("stream", False)
        request = self.transport.request if hasattr(self.transport, "request") else self.transport
        response = request(
            method,
            url,
            headers=headers,
            timeout=self.timeout,
            **kwargs,
        )
        if hasattr(response, "raise_for_status"):
            response.raise_for_status()
        if stream:
            return response
        if isinstance(response, Mapping):
            return response
        if hasattr(response, "json"):
            return response.json()
        return response

    @staticmethod
    def _response_id(data: Any, *names: str) -> Optional[str]:
        if not isinstance(data, Mapping):
            return None
        for name in names:
            value = data.get(name)
            if value is not None:
                return str(value)
        return None

    def _create_session(self, job_id: int, project: Optional[str]) -> str:
        data = self._request(
            "POST",
            "/v1/sessions",
            json={
                "harness": self.harness,
                "metadata": {"job_id": str(job_id), "project": project},
            },
        )
        session_id = self._response_id(data, "session_id", "id")
        if not session_id:
            raise RuntimeError("HarnessRouter did not return a session_id when creating a UHP session")
        return session_id

    def _submit_task(
        self,
        session_id: str,
        idea: str,
        model: str,
        context: Optional[str],
        schema: Optional[str],
        budget_cents: int,
        options: Optional[Dict[str, Any]],
    ) -> Dict[str, Any]:
        payload = {
            "prompt": idea,
            "model": model,
            "context": context,
            "schema": schema,
            "budget_cents": budget_cents,
            "options": options or {},
        }
        data = self._request("POST", f"/v1/sessions/{session_id}/tasks", json=payload)
        if not isinstance(data, Mapping):
            raise RuntimeError("HarnessRouter returned an invalid task response")
        return dict(data)

    def execute_task(
        self,
        idea: str,
        job_id: int,
        model: str,
        context: Optional[str] = None,
        schema: Optional[str] = None,
        budget_cents: int = 0,
        project: Optional[str] = None,
        options: Optional[Dict[str, Any]] = None,
    ) -> UHPTaskResult:
        """Create a UHP session, submit one task, and normalize its response."""
        session_id = self._create_session(job_id, project)
        self._tasks[str(job_id)] = {"session_id": session_id}
        data = self._submit_task(
            session_id, idea, model, context, schema, budget_cents, options
        )
        task_id = self._response_id(data, "task_id", "id")
        if task_id:
            self._tasks[str(job_id)]["task_id"] = task_id

        success = bool(data.get("success", data.get("status") not in {"failed", "error"}))
        result_data = data.get("result", data.get("output", data.get("content")))
        error = data.get("error", data.get("error_message"))
        return UHPTaskResult(
            success=success,
            result_data=result_data,
            error_message=str(error) if error else None,
            model_used=data.get("model", model),
            execution_time_ms=int(data.get("execution_time_ms", 0) or 0),
            session_id=session_id,
            task_id=task_id,
        )

    def stream_task(
        self,
        idea: str,
        job_id: int,
        model: str,
        context: Optional[str] = None,
        schema: Optional[str] = None,
        budget_cents: int = 0,
        project: Optional[str] = None,
        options: Optional[Dict[str, Any]] = None,
    ) -> Iterator[Dict[str, Any]]:
        """Submit a task and yield decoded UHP event frames."""
        session_id = self._create_session(job_id, project)
        self._tasks[str(job_id)] = {"session_id": session_id}
        task_data = self._submit_task(
            session_id, idea, model, context, schema, budget_cents, options
        )
        task_id = self._response_id(task_data, "task_id", "id")
        if task_id:
            self._tasks[str(job_id)]["task_id"] = task_id

        response = self._request(
            "GET", f"/v1/sessions/{session_id}/events", stream=True
        )
        lines = response.iter_lines(decode_unicode=True) if hasattr(response, "iter_lines") else response
        for line in lines:
            if not line:
                continue
            if isinstance(line, bytes):
                line = line.decode("utf-8")
            if line.startswith("data:"):
                line = line[5:].strip()
            try:
                event = json.loads(line)
            except (TypeError, json.JSONDecodeError):
                event = {"type": "token", "data": line}
            yield event

    def cancel_task(self, job_id: int) -> bool:
        """Cancel the UHP task associated with a Hermes job."""
        task = self._tasks.get(str(job_id))
        if not task:
            return False
        self._request(
            "POST",
            f"/v1/sessions/{task['session_id']}/cancel",
            json={"task_id": task.get("task_id")},
        )
        return True

    def test_connection(self) -> bool:
        """Check HarnessRouter availability without submitting a task."""
        try:
            self._request("GET", "/health")
            return True
        except Exception as exc:
            logger.error("UHP connection test failed: %s", exc)
            return False

    def get_available_models(self) -> list[str]:
        """Return models advertised by HarnessRouter, when available."""
        try:
            data = self._request("GET", "/v1/models")
            if isinstance(data, Mapping):
                models = data.get("models", [])
            else:
                models = data
            return [str(model.get("id", model)) if isinstance(model, Mapping) else str(model) for model in models]
        except Exception as exc:
            logger.error("Failed to get UHP models: %s", exc)
            return []
