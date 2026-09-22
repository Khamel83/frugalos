"""Copilot SDK adapter for the runner execution contract.

The SDK is deliberately treated as an injected dependency.  This keeps tests
and the runner independent from Copilot credentials, process management, and
SDK event classes.
"""

from __future__ import annotations

import asyncio
import inspect
import time
from collections.abc import AsyncIterable, Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any, Callable, Optional, Type


@dataclass(frozen=True)
class CopilotExecutionRequest:
    """Runner-side input for one Copilot execution."""

    goal: str
    context: Any = ""
    constraints: Any = ""
    output_format: Any = ""
    session_id: Optional[str] = None
    metadata: Mapping[str, Any] = field(default_factory=dict)
    system_constraints: Any = None
    output_requirements: Any = None

    def __post_init__(self) -> None:
        if not self.constraints and self.system_constraints is not None:
            object.__setattr__(self, "constraints", self.system_constraints)
        if not self.output_format and self.output_requirements is not None:
            object.__setattr__(self, "output_format", self.output_requirements)


@dataclass(frozen=True)
class CopilotMessage:
    """Fallback typed message used when the injected SDK has no message type."""

    role: str
    content: str


@dataclass(frozen=True)
class CopilotRequest:
    """Fallback typed request used when the injected SDK has no request type."""

    messages: tuple[Any, ...]
    session_id: Optional[str] = None
    output_format: str = ""


@dataclass(frozen=True)
class CopilotExecutionFailure:
    """Typed failure that can cross the runner boundary safely."""

    code: str
    message: str
    details: Mapping[str, Any] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        return {"code": self.code, "message": self.message, "details": dict(self.details)}


class ExecutionResult(dict[str, Any]):
    """Mapping-compatible normalized result returned to the runner."""

    def __init__(
        self,
        *,
        success: bool,
        output: Optional[str],
        usage: Mapping[str, Any],
        latency_s: float,
        session_id: Optional[str],
        failure: Optional[CopilotExecutionFailure] = None,
    ) -> None:
        super().__init__(
            success=success,
            output=output,
            usage=dict(usage),
            latency_s=latency_s,
            session_id=session_id,
            failure=failure,
        )

    @property
    def success(self) -> bool:
        return bool(self["success"])

    @property
    def output(self) -> Optional[str]:
        return self["output"]

    @property
    def usage(self) -> dict[str, Any]:
        return self["usage"]

    @property
    def latency_s(self) -> float:
        return float(self["latency_s"])

    @property
    def session_id(self) -> Optional[str]:
        return self["session_id"]

    @property
    def failure(self) -> Optional[CopilotExecutionFailure]:
        return self["failure"]

    @property
    def error(self) -> Optional[CopilotExecutionFailure]:
        """Compatibility name for callers that use ``error`` for failures."""

        return self.failure


class CopilotAdapter:
    """Translate runner requests and consume a Copilot-like SDK client.

    ``client`` is intentionally duck-typed.  A real SDK client or a fake test
    client may expose ``Message``/``Request`` classes, ``execute``, or the
    common ``create_session`` + ``send`` pair.  SDK objects are converted to
    primitives before a result leaves this class.
    """

    def __init__(
        self,
        client: Any,
        *,
        message_type: Optional[Type[Any]] = None,
        request_type: Optional[Type[Any]] = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.client = client
        self.message_type = message_type or getattr(client, "Message", None)
        self.request_type = (
            request_type
            or getattr(client, "Request", None)
            or getattr(client, "SessionConfig", None)
            or getattr(client, "CopilotRequest", None)
        )
        self._clock = clock

    def _build_request(self, request: CopilotExecutionRequest) -> Any:
        """Build the SDK request inside the executor boundary."""

        system_content = self._stringify(request.constraints).strip()
        system_content = system_content or "Follow the runner's system constraints."
        user_content = (
            f"Goal:\n{self._stringify(request.goal)}\n\n"
            f"Supplied context:\n{self._stringify(request.context)}\n\n"
            f"Required output format:\n{self._stringify(request.output_format)}"
        )
        messages = (
            self._build_message("system", system_content),
            self._build_message("user", user_content),
        )
        fields = {
            "messages": messages,
            "session_id": request.session_id,
            "output_format": request.output_format,
        }
        return self._build_typed(self.request_type or CopilotRequest, fields, messages)

    def execute(
        self,
        request: CopilotExecutionRequest | Mapping[str, Any] | None = None,
        **kwargs: Any,
    ) -> ExecutionResult:
        """Execute one request and return a runner-compatible normalized mapping."""

        normalized_request = self._coerce_request(request, kwargs)
        started = self._clock()
        session_id = normalized_request.session_id
        try:
            sdk_request = self._build_request(normalized_request)
            raw_response, response_session_id = self._call_client(sdk_request, session_id)
            if response_session_id:
                session_id = response_session_id
            output, usage, event_session_id = self._consume_response(raw_response)
            if event_session_id:
                session_id = event_session_id
            if not output.strip():
                raise _AdapterError(
                    "missing_final_output", "Copilot returned no non-empty final output.", usage=usage
                )
            return ExecutionResult(
                success=True,
                output=output,
                usage=usage,
                latency_s=max(0.0, self._clock() - started),
                session_id=session_id,
            )
        except _AdapterError as exc:
            if exc.session_id:
                session_id = exc.session_id
            return ExecutionResult(
                success=False,
                output=None,
                usage=getattr(exc, "usage", {}),
                latency_s=max(0.0, self._clock() - started),
                session_id=session_id,
                failure=CopilotExecutionFailure(exc.code, str(exc), exc.details),
            )
        except Exception as exc:  # SDK failures must become typed execution failures.
            return ExecutionResult(
                success=False,
                output=None,
                usage={},
                latency_s=max(0.0, self._clock() - started),
                session_id=session_id,
                failure=CopilotExecutionFailure(
                    "sdk_error", str(exc) or exc.__class__.__name__, {"exception": exc.__class__.__name__}
                ),
            )

    def run(self, request: CopilotExecutionRequest | Mapping[str, Any] | None = None, **kwargs: Any) -> ExecutionResult:
        """Alias matching executor-style callers."""

        return self.execute(request, **kwargs)

    def _call_client(self, sdk_request: Any, session_id: Optional[str]) -> tuple[Any, Optional[str]]:
        if hasattr(self.client, "execute"):
            return self.client.execute(sdk_request), self._session_id(self.client)

        session = None
        if session_id and hasattr(self.client, "resume_session"):
            session = self._resolve(self.client.resume_session(session_id))
        elif hasattr(self.client, "create_session"):
            session = self._create_session(sdk_request)
        if session is not None:
            if not hasattr(session, "send"):
                raise _AdapterError("invalid_sdk", "Copilot session does not provide send().")
            return session.send(sdk_request), self._session_id(session)
        if hasattr(self.client, "send"):
            return self.client.send(sdk_request), self._session_id(self.client)
        raise _AdapterError("invalid_sdk", "Copilot client provides neither execute() nor send().")

    def _create_session(self, sdk_request: Any) -> Any:
        creator = self.client.create_session
        try:
            session = creator(sdk_request)
        except TypeError as first_error:
            try:
                session = creator()
            except TypeError:
                raise first_error
        return self._resolve(session)

    def _consume_response(self, response: Any) -> tuple[str, dict[str, Any], Optional[str]]:
        response = self._resolve(response)
        if isinstance(response, AsyncIterable):
            return self._consume_async(response)
        if self._is_event_stream(response):
            return self._consume_events(response)
        event_type = self._event_type(response)
        event_usage = self._usage(response)
        if event_type in {"error", "failed", "failure"} or "error" in event_type:
            raise _AdapterError(
                "sdk_error",
                self._event_message(response) or "Copilot reported an error.",
                usage=event_usage,
                session_id=self._session_id(response),
            )
        if any(word in event_type for word in ("interrupt", "cancel", "abort")):
            raise _AdapterError(
                "interrupted",
                self._event_message(response) or "Copilot execution was interrupted.",
                usage=event_usage,
                session_id=self._session_id(response),
            )
        content, usage, session_id, final = self._extract_response(response)
        if not final:
            raise _AdapterError(
                "malformed_final_output",
                "Copilot final response has no textual content.",
                usage=usage,
                session_id=session_id,
            )
        return content, usage, session_id

    def _consume_async(self, response: AsyncIterable[Any]) -> tuple[str, dict[str, Any], Optional[str]]:
        async def collect() -> list[Any]:
            return [item async for item in response]

        try:
            events = asyncio.run(collect())
        except RuntimeError as exc:
            raise _AdapterError("sdk_error", "Cannot consume async Copilot response in a running event loop.") from exc
        return self._consume_events(events)

    def _consume_events(self, events: Iterable[Any]) -> tuple[str, dict[str, Any], Optional[str]]:
        chunks: list[str] = []
        final_output: Optional[str] = None
        usage: dict[str, Any] = {}
        session_id: Optional[str] = None
        saw_final = False
        try:
            iterator = iter(events)
        except TypeError as exc:
            raise _AdapterError("malformed_response", "Copilot response is not an event stream.") from exc
        for event in iterator:
            event_type = self._event_type(event)
            event_usage = self._usage(event)
            if event_usage:
                usage.update(event_usage)
            event_session_id = self._session_id(event)
            if event_session_id:
                session_id = event_session_id
            if event_type in {"error", "failed", "failure"} or "error" in event_type:
                raise _AdapterError(
                    "sdk_error",
                    self._event_message(event) or "Copilot reported an error.",
                    usage=usage,
                    session_id=session_id,
                )
            if any(word in event_type for word in ("interrupt", "cancel", "abort")):
                raise _AdapterError(
                    "interrupted",
                    self._event_message(event) or "Copilot execution was interrupted.",
                    usage=usage,
                    session_id=session_id,
                )
            if "delta" in event_type or "chunk" in event_type:
                delta = self._text(event)
                if delta is not None:
                    chunks.append(delta)
                continue
            content = self._text(event)
            is_final_event = (
                ("message" in event_type or "final" in event_type)
                and not any(word in event_type for word in ("started", "created", "complete"))
            )
            if is_final_event:
                saw_final = True
                if content is not None:
                    final_output = content
                continue
            content, _, _, is_final = self._extract_response(event)
            if is_final:
                final_output = content
                saw_final = True
        if not saw_final:
            raise _AdapterError(
                "missing_final_output",
                "Copilot event stream ended without a final response.",
                usage=usage,
                session_id=session_id,
            )
        if final_output is None:
            if chunks:
                final_output = "".join(chunks)
            else:
                raise _AdapterError(
                    "malformed_final_output",
                    "Copilot final response is not textual.",
                    usage=usage,
                    session_id=session_id,
                )
        if not final_output:
            if chunks:
                final_output = "".join(chunks)
            else:
                raise _AdapterError(
                    "missing_final_output",
                    "Copilot returned an empty final response.",
                    usage=usage,
                    session_id=session_id,
                )
        return final_output, usage, session_id



    def _extract_response(self, value: Any) -> tuple[str, dict[str, Any], Optional[str], bool]:
        event_type = self._event_type(value)
        content = self._text(value)
        if content is None and event_type and any(word in event_type for word in ("idle", "started", "created", "complete")):
            return "", self._usage(value), self._session_id(value), False
        final = content is not None and not ("delta" in event_type or "chunk" in event_type)
        return content or "", self._usage(value), self._session_id(value), final

    def _build_message(self, role: str, content: str) -> Any:
        return self._build_typed(self.message_type or CopilotMessage, {"role": role, "content": content}, None)

    @staticmethod
    def _build_typed(klass: Type[Any], fields: dict[str, Any], positional: Any) -> Any:
        try:
            return klass(**fields)
        except TypeError:
            if positional is not None:
                try:
                    return klass(positional)
                except TypeError:
                    pass
            if "role" in fields:
                for aliases in (
                    {"type": fields["role"], "text": fields["content"]},
                    {"role": fields["role"], "text": fields["content"]},
                ):
                    try:
                        return klass(**aliases)
                    except TypeError:
                        pass
                try:
                    return klass(fields["role"], fields["content"])
                except TypeError:
                    pass
            if "messages" in fields:
                for request_fields in (
                    {
                        "messages": fields["messages"],
                        "session_id": fields["session_id"],
                        "output_format": fields["output_format"],
                    },
                    {"messages": fields["messages"], "output_format": fields["output_format"]},
                    {"messages": fields["messages"]},
                ):
                    try:
                        return klass(**request_fields)
                    except TypeError:
                        pass
                try:
                    return klass(fields["messages"])
                except TypeError:
                    pass
            raise _AdapterError("invalid_sdk", f"Unable to construct SDK {klass.__name__}.")
    @staticmethod
    def _coerce_request(request: Any, kwargs: dict[str, Any]) -> CopilotExecutionRequest:
        if request is None:
            request = kwargs
        elif kwargs:
            raise TypeError("pass either request or request fields, not both")
        if isinstance(request, CopilotExecutionRequest):
            return request
        if not isinstance(request, Mapping):
            raise TypeError("request must be CopilotExecutionRequest or a mapping")
        data = dict(request)
        if "system_constraints" in data and "constraints" not in data:
            data["constraints"] = data.pop("system_constraints")
        if "output_requirements" in data and "output_format" not in data:
            data["output_format"] = data.pop("output_requirements")
        return CopilotExecutionRequest(**data)

    @staticmethod
    def _resolve(value: Any) -> Any:
        if inspect.isawaitable(value):
            try:
                return asyncio.run(value)
            except RuntimeError as exc:
                raise _AdapterError("sdk_error", "Cannot await Copilot response in a running event loop.") from exc
        return value

    @staticmethod
    def _is_event_stream(value: Any) -> bool:
        return not isinstance(value, (str, bytes, Mapping)) and isinstance(value, Iterable)

    @classmethod
    def _event_type(cls, value: Any) -> str:
        raw = cls._field(value, "type", "event", "kind", default="")
        return str(raw or "").lower().replace("_", ".")

    @classmethod
    def _text(cls, value: Any) -> Optional[str]:
        if isinstance(value, str):
            return value
        raw = cls._field(value, "delta_content", "delta", "content", "text", default=None)
        if raw is None:
            data = cls._field(value, "data", "message", "response", default=None)
            if data is not None and data is not value:
                return cls._text(data)
            return None
        if isinstance(raw, str):
            return raw
        if isinstance(raw, Mapping):
            return cls._text(raw)
        return None

    @classmethod
    def _usage(cls, value: Any) -> dict[str, Any]:
        usage = cls._field(value, "usage", default=None)
        if usage is None:
            data = cls._field(value, "data", "message", "response", default=None)
            if data is not None and data is not value:
                return cls._usage(data)
            return {}
        return cls._plain_mapping(usage)

    @classmethod
    def _session_id(cls, value: Any) -> Optional[str]:
        raw = cls._field(value, "session_id", "sessionId", default=None)
        if raw is None:
            data = cls._field(value, "data", default=None)
            if data is not None and data is not value:
                return cls._session_id(data)
        return str(raw) if raw is not None else None

    @classmethod
    def _event_message(cls, value: Any) -> Optional[str]:
        raw = cls._field(value, "error", "message", "detail", default=None)
        if raw is None:
            data = cls._field(value, "data", default=None)
            if data is not None and data is not value:
                return cls._event_message(data)
        return str(raw) if raw is not None else None

    @staticmethod
    def _field(value: Any, *names: str, default: Any = None) -> Any:
        for name in names:
            if isinstance(value, Mapping) and name in value:
                candidate = value[name]
            elif hasattr(value, name):
                candidate = getattr(value, name)
            else:
                continue
            if candidate is not None:
                return candidate
        return default

    @classmethod
    def _plain_mapping(cls, value: Any) -> dict[str, Any]:
        if isinstance(value, Mapping):
            return {str(key): cls._plain_value(item) for key, item in value.items()}
        if hasattr(value, "model_dump"):
            return cls._plain_mapping(value.model_dump())
        if hasattr(value, "dict"):
            return cls._plain_mapping(value.dict())
        if hasattr(value, "__dict__"):
            return {str(key): cls._plain_value(item) for key, item in vars(value).items() if not key.startswith("_")}
        return {}

    @classmethod
    def _plain_value(cls, value: Any) -> Any:
        if value is None or isinstance(value, (bool, int, float, str)):
            return value
        if isinstance(value, bytes):
            return value.decode("utf-8", errors="replace")
        if isinstance(value, Mapping):
            return {str(key): cls._plain_value(item) for key, item in value.items()}
        if isinstance(value, (list, tuple, set)):
            return [cls._plain_value(item) for item in value]
        if hasattr(value, "model_dump"):
            return cls._plain_value(value.model_dump())
        if hasattr(value, "dict"):
            return cls._plain_value(value.dict())
        if hasattr(value, "__dict__"):
            return cls._plain_mapping(value)
        return str(value)

    @staticmethod
    def _stringify(value: Any) -> str:
        if value is None:
            return ""
        if isinstance(value, str):
            return value
        if isinstance(value, Mapping):
            return "; ".join(f"{key}: {CopilotAdapter._stringify(item)}" for key, item in value.items())
        if isinstance(value, (list, tuple, set)):
            return "\n".join(CopilotAdapter._stringify(item) for item in value)
        return str(value)


class _AdapterError(Exception):
    def __init__(
        self,
        code: str,
        message: str,
        details: Optional[Mapping[str, Any]] = None,
        usage: Optional[Mapping[str, Any]] = None,
        session_id: Optional[str] = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.details = dict(details or {})
        self.usage = dict(usage or {})
        self.session_id = session_id
