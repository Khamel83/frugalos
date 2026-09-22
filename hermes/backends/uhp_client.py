"""Small HTTP client for HarnessRouter's Unified Harness Protocol."""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from typing import Any, Mapping, Optional, Protocol
from urllib.parse import quote

import requests

from ..config import Config


class UHPError(Exception):
    """Base class for UHP client failures."""


class UHPTransportError(UHPError):
    """The request could not be sent or a response could not be received."""

    def __init__(self, message: str, *, operation: str, url: str, cause: Exception):
        super().__init__(message)
        self.operation = operation
        self.url = url
        self.cause = cause


class UHPHTTPError(UHPError):
    """The server returned a non-success HTTP status without a UHP error frame."""

    def __init__(
        self,
        message: str,
        *,
        status_code: int,
        operation: str,
        url: str,
        response_body: Any = None,
    ):
        super().__init__(message)
        self.status_code = status_code
        self.operation = operation
        self.url = url
        self.response_body = response_body


class UHPResponseError(UHPError):
    """The server response was not valid JSON or did not have a usable shape."""

    def __init__(
        self,
        message: str,
        *,
        operation: str,
        url: str,
        payload: Any = None,
        status_code: Optional[int] = None,
    ):
        super().__init__(message)
        self.operation = operation
        self.url = url
        self.payload = payload
        self.status_code = status_code


class UHPRemoteError(UHPError):
    """The server returned a structured UHP error frame."""

    def __init__(
        self,
        message: str,
        *,
        error_type: Optional[str],
        code: Optional[str],
        error_message: str,
        param: Optional[str],
        detail: Any,
        operation: str,
        url: str,
        status_code: Optional[int] = None,
        payload: Any = None,
    ):
        super().__init__(message)
        self.error_type = error_type
        self.code = code
        self.error_message = error_message
        self.param = param
        self.detail = detail
        self.operation = operation
        self.url = url
        self.status_code = status_code
        self.payload = payload


# Descriptive aliases for callers that prefer the protocol terminology.
UHPMalformedResponseError = UHPResponseError
UHPErrorFrame = UHPRemoteError


class UHPTransport(Protocol):
    """Minimal transport surface required by :class:`UHPClient`."""

    def request(self, method: str, url: str, **kwargs: Any) -> Any:
        """Send one HTTP request and return a response-like object."""


@dataclass(frozen=True)
class UHPConfig:
    """Runtime settings for a HarnessRouter HTTP connection."""

    base_url: str = "http://localhost:3000"
    auth_token: Optional[str] = None
    connect_timeout: float = 5.0
    read_timeout: float = 300.0
    headers: Mapping[str, str] = field(default_factory=dict)

    @classmethod
    def from_config(cls, config: Optional[Any] = None) -> "UHPConfig":
        if config is None:
            values = Config().get_uhp_config()
        elif isinstance(config, cls):
            return config
        elif hasattr(config, "get_uhp_config"):
            values = config.get_uhp_config()
        elif isinstance(config, Mapping):
            values = config
            for key in ("uhp", "harnessrouter"):
                candidate = config.get(key)
                if isinstance(candidate, Mapping):
                    values = candidate
                    break
            else:
                backends = config.get("backends")
                if isinstance(backends, Mapping):
                    candidate = backends.get("harnessrouter")
                    if isinstance(candidate, Mapping):
                        values = candidate
        else:
            raise TypeError("config must be Config, UHPConfig, or a mapping")
        if not isinstance(values, Mapping):
            raise TypeError("UHP configuration must be a mapping")

        values = dict(values)
        return cls(
            base_url=str(values.get("base_url") or cls.base_url),
            auth_token=values.get("auth_token"),
            connect_timeout=float(values.get("connect_timeout", cls.connect_timeout)),
            read_timeout=float(values.get("read_timeout", cls.read_timeout)),
            headers=dict(values.get("headers") or {}),
        )


@dataclass(frozen=True)
class UHPResponse:
    """Decoded JSON response with common UHP fields exposed explicitly."""

    data: Mapping[str, Any]
    status_code: int = 200
    headers: Mapping[str, str] = field(default_factory=dict)

    @property
    def session_id(self) -> Optional[str]:
        return _find_session_id(self.data)

    @property
    def task_id(self) -> Optional[str]:
        return _first_string(self.data, "task_id", "taskId", "response_id", "responseId", "id")

    @property
    def status(self) -> Optional[str]:
        value = self.data.get("status")
        return value if isinstance(value, str) else None

    @property
    def result(self) -> Any:
        return self.data.get("result", self.data.get("output"))

    def get(self, key: str, default: Any = None) -> Any:
        return self.data.get(key, default)

    def __getitem__(self, key: str) -> Any:
        return self.data[key]


class UHPClient:
    """Synchronous JSON client for the session-oriented UHP surface.

    ``transport`` may be a ``requests.Session``-compatible object or a callable with
    the same ``(method, url, **kwargs)`` signature. Tests can therefore provide a
    deterministic fake without starting HarnessRouter.
    """

    def __init__(
        self,
        config: Optional[Any] = None,
        transport: Optional[Any] = None,
        *,
        base_url: Optional[str] = None,
        auth_token: Optional[str] = None,
        connect_timeout: Optional[float] = None,
        read_timeout: Optional[float] = None,
        headers: Optional[Mapping[str, str]] = None,
        timeout: Optional[float | tuple[float, float]] = None,
    ):
        client_config = UHPConfig.from_config(config)
        overrides: dict[str, Any] = {}
        if base_url is not None:
            overrides["base_url"] = base_url
        if auth_token is not None:
            overrides["auth_token"] = auth_token
        if connect_timeout is not None:
            overrides["connect_timeout"] = connect_timeout
        if read_timeout is not None:
            overrides["read_timeout"] = read_timeout
        if timeout is not None:
            if isinstance(timeout, tuple):
                if len(timeout) != 2:
                    raise ValueError("timeout tuple must contain connect and read values")
                overrides["connect_timeout"], overrides["read_timeout"] = timeout
            else:
                overrides["connect_timeout"] = timeout
                overrides["read_timeout"] = timeout
        if headers is not None:
            merged_headers = dict(client_config.headers)
            merged_headers.update(headers)
            overrides["headers"] = merged_headers
        self.config = replace(client_config, **overrides)
        self.transport = transport if transport is not None else requests.Session()

    def create_session(self, metadata: Optional[Mapping[str, Any]] = None, **options: Any) -> str:
        """Create a session and return its server-assigned identifier."""
        payload = dict(metadata or {})
        payload.update(options)
        response = self._request("POST", "/v1/sessions", payload, operation_name="create_session")
        session_id = response.session_id
        if not session_id:
            raise UHPResponseError(
                "UHP create_session response did not include a session identifier",
                operation="create_session",
                url=self._url("/v1/sessions"),
                payload=response.data,
                status_code=response.status_code,
            )
        return session_id

    def submit_task(
        self,
        session_id: str,
        task: Any,
        metadata: Optional[Mapping[str, Any]] = None,
        **options: Any,
    ) -> UHPResponse:
        """Submit one task to an existing session and decode its response."""
        payload = dict(task) if isinstance(task, Mapping) else {"task": task}
        if metadata is not None:
            payload["metadata"] = dict(metadata)
        payload.update(options)
        return self._request(
            "POST",
            f"/v1/sessions/{quote(str(session_id), safe='')}/tasks",
            payload,
            operation_name="submit_task",
        )

    def cancel_session(self, session_id: str, **options: Any) -> UHPResponse:
        """Request cancellation of work currently running in a session."""
        return self._request(
            "POST",
            f"/v1/sessions/{quote(str(session_id), safe='')}/cancel",
            options,
            operation_name="cancel_session",
        )

    def cancel(self, session_id: str, **options: Any) -> UHPResponse:
        """Compatibility shorthand for :meth:`cancel_session`."""
        return self.cancel_session(session_id, **options)

    def _request(
        self,
        method: str,
        path: str,
        payload: Mapping[str, Any],
        *,
        operation_name: Optional[str] = None,
    ) -> UHPResponse:
        operation = operation_name or f"{method} {path}"
        url = self._url(path)
        request = getattr(self.transport, "request", self.transport)
        try:
            response = request(
                method,
                url,
                headers=self._headers(),
                json=dict(payload),
                timeout=(self.config.connect_timeout, self.config.read_timeout),
            )
        except Exception as exc:
            raise UHPTransportError(
                f"UHP transport failed during {operation} at {url}: {exc}",
                operation=operation,
                url=url,
                cause=exc,
            ) from exc

        try:
            status_code = int(getattr(response, "status_code", 200))
        except (TypeError, ValueError) as exc:
            raise UHPResponseError(
                f"UHP transport returned an invalid HTTP status for {operation} at {url}",
                operation=operation,
                url=url,
                payload=getattr(response, "status_code", None),
            ) from exc

        try:
            response_headers = dict(getattr(response, "headers", {}) or {})
        except (TypeError, ValueError) as exc:
            raise UHPResponseError(
                f"UHP transport returned invalid response headers for {operation} at {url}",
                operation=operation,
                url=url,
                status_code=status_code,
                payload=getattr(response, "headers", None),
            ) from exc
        response_body = getattr(response, "text", None)
        if status_code == 204:
            return UHPResponse({}, status_code=status_code, headers=response_headers)

        try:
            payload_data = response.json() if hasattr(response, "json") else response
        except Exception as exc:
            if status_code < 200 or status_code >= 300:
                raise UHPHTTPError(
                    f"UHP server returned HTTP {status_code} for {operation}; response was not JSON",
                    status_code=status_code,
                    operation=operation,
                    url=url,
                    response_body=response_body,
                ) from exc
            raise UHPResponseError(
                f"UHP server returned invalid JSON for {operation} at {url}",
                operation=operation,
                url=url,
                status_code=status_code,
                payload=response_body,
            ) from exc

        if status_code < 200 or status_code >= 300:
            if isinstance(payload_data, Mapping) and (
                payload_data.get("error") is not None
                or payload_data.get("object") == "error"
                or payload_data.get("type") == "error"
            ):
                raise self._remote_error(payload_data, operation, url, status_code)
            raise UHPHTTPError(
                f"UHP server returned HTTP {status_code} for {operation} at {url}",
                status_code=status_code,
                operation=operation,
                url=url,
                response_body=payload_data,
            )

        if not isinstance(payload_data, Mapping):
            raise UHPResponseError(
                f"UHP server returned a non-object JSON response for {operation} at {url}",
                operation=operation,
                url=url,
                status_code=status_code,
                payload=payload_data,
            )
        if (
            payload_data.get("error") is not None
            or payload_data.get("object") == "error"
            or payload_data.get("type") == "error"
        ):
            raise self._remote_error(payload_data, operation, url, status_code)
        return UHPResponse(dict(payload_data), status_code=status_code, headers=response_headers)

    def _headers(self) -> dict[str, str]:
        headers = {"Accept": "application/json", "Content-Type": "application/json"}
        headers.update(self.config.headers)
        if self.config.auth_token and not any(
            key.lower() == "authorization" for key in headers
        ):
            headers["Authorization"] = f"Bearer {self.config.auth_token}"
        return headers

    def _url(self, path: str) -> str:
        base_url = self.config.base_url.rstrip("/")
        if base_url.endswith("/v1") and path.startswith("/v1/"):
            path = path[3:]
        return f"{base_url}{path}"

    @staticmethod
    def _remote_error(
        payload: Mapping[str, Any], operation: str, url: str, status_code: int
    ) -> UHPRemoteError:
        raw_error = payload.get("error")
        if isinstance(raw_error, Mapping):
            error = raw_error
        elif payload.get("object") == "error" or payload.get("type") == "error":
            error = payload
        else:
            error = {"message": str(raw_error)}
        error_message = str(error.get("message") or error.get("detail") or "UHP server reported an error")
        code = error.get("code")
        error_type = error.get("type")
        message = f"UHP remote error for {operation} at {url}"
        if status_code is not None:
            message += f" (HTTP {status_code})"
        message += f": {error_message}"
        if code:
            message += f" (code={code})"
        return UHPRemoteError(
            message,
            error_type=error_type,
            code=code,
            error_message=error_message,
            param=error.get("param"),
            detail=error.get("detail"),
            operation=operation,
            url=url,
            status_code=status_code,
            payload=payload,
        )


def _first_string(payload: Mapping[str, Any], *keys: str) -> Optional[str]:
    for key in keys:
        value = payload.get(key)
        if isinstance(value, str) and value:
            return value
    return None


def _find_session_id(payload: Mapping[str, Any]) -> Optional[str]:
    direct = _first_string(payload, "session_id", "sessionId")
    if direct:
        return direct

    for key in ("session", "data", "metadata"):
        nested = payload.get(key)
        if isinstance(nested, Mapping):
            nested_id = _first_string(nested, "session_id", "sessionId")
            if nested_id:
                return nested_id
            if key == "session":
                nested_id = _first_string(nested, "id")
                if nested_id:
                    return nested_id

    return _first_string(payload, "id")


__all__ = [
    "UHPClient",
    "UHPConfig",
    "UHPResponse",
    "UHPError",
    "UHPTransportError",
    "UHPHTTPError",
    "UHPResponseError",
    "UHPMalformedResponseError",
    "UHPRemoteError",
    "UHPErrorFrame",
]
