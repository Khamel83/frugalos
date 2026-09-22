"""HarnessRouter UHP streaming adapter for Hermes.

The adapter deliberately keeps the wire protocol at the edge.  UHP events are
translated as they arrive into the existing ``ActiveStream`` API, so callers do
not have to buffer a task before rendering progress.
"""

from __future__ import annotations

import asyncio
import inspect
import json
import logging
from dataclasses import dataclass, field
from typing import Any, AsyncIterable, Callable, Dict, Mapping, Optional

from ..streaming.streaming_manager import ActiveStream

logger = logging.getLogger(__name__)

EventCallback = Callable[[Dict[str, Any]], Any]


class UHPBackendError(RuntimeError):
    """Base error raised when a UHP stream cannot produce a valid result."""


class UHPMalformedEventError(UHPBackendError):
    """Raised when a UHP frame is not structurally valid."""


class UHPCancelledError(UHPBackendError):
    """Raised internally for a UHP cancellation terminal frame."""


@dataclass
class UHPExecutionResult:
    """Hermes-facing result of one UHP execution."""

    success: bool
    result_data: Any = None
    error_message: Optional[str] = None
    session_id: Optional[str] = None
    response_id: Optional[str] = None
    status: str = "failed"
    metadata: Dict[str, Any] = field(default_factory=dict)
    usage: Optional[Dict[str, Any]] = None
    cancelled: bool = False

    @property
    def result(self) -> Any:
        """Compatibility alias used by backend callers."""
        return self.result_data


class UHPBackend:
    """Consume HarnessRouter UHP events and publish Hermes stream events.

    ``client`` is intentionally duck-typed.  The production client can expose
    any of ``stream_response``, ``stream_task``, ``stream_session_events`` or
    ``stream_session``; tests can inject an async iterable directly with
    ``event_source``.  ``stream`` may be Hermes' :class:`ActiveStream`, while
    ``callback`` receives small dictionaries matching the existing event type
    names (``token``, ``metadata``, ``function_call``, ``function_result``,
    ``error`` and ``completed``).
    """

    _IGNORABLE_TYPES = {
        "keepalive",
        "heartbeat",
        "ping",
        "comment",
        "response.keepalive",
        "session.keepalive",
        "response.queued",
        "response.output_item.added",  # handled only when it is a tool item
        "response.content_part.added",
        "response.content_part.done",
        "response.output_text.annotation.added",
        "response.reasoning_summary_part.added",
        "response.reasoning_summary_text.delta",
        "response.reasoning_summary_part.done",
    }
    _CANCELLATION_STATUSES = {"cancelled", "canceled"}
    _FAILURE_STATUSES = {"failed", "failure", "error", "incomplete"}
    _TERMINAL_TYPES = {
        "response.completed": "completed",
        "response.done": "completed",
        "response.succeeded": "completed",
        "session.completed": "completed",
        "session.done": "completed",
        "response.incomplete": "incomplete",
        "response.failed": "failed",
        "response.error": "failed",
        "session.failed": "failed",
        "session.error": "failed",
        "error": "failed",
        "completed": "completed",
        "complete": "completed",
        "completion": "completed",
        "failure": "failed",
        "failed": "failed",
        "response.cancelled": "cancelled",
        "response.canceled": "cancelled",
        "session.cancelled": "cancelled",
        "session.canceled": "cancelled",
        "cancelled": "cancelled",
        "canceled": "cancelled",
        "cancel": "cancelled",
        "cancellation": "cancelled",
    }

    def __init__(
        self,
        client: Any = None,
        *,
        event_source: Any = None,
        stream: Optional[ActiveStream] = None,
    ):
        if event_source is None and client is not None and hasattr(client, "__aiter__"):
            event_source, client = client, None
        self.client = client
        self.event_source = event_source
        self.stream = stream
        self._active_sessions: Dict[str, Any] = {}
        self._cancelled_sessions: set[str] = set()


    async def execute_task(self, *args: Any, **kwargs: Any) -> UHPExecutionResult:
        """Compatibility alias for task-oriented backend callers."""
        return await self.execute(*args, **kwargs)

    async def execute(
        self,
        prompt: str,
        *,
        metadata: Optional[Mapping[str, Any]] = None,
        event_source: Any = None,
        stream: Optional[ActiveStream] = None,
        callback: Optional[EventCallback] = None,
        event_callback: Optional[EventCallback] = None,
        on_event: Optional[EventCallback] = None,
        **task_metadata: Any,
    ) -> UHPExecutionResult:
        """Run a task and consume its UHP stream incrementally."""

        callback = callback or event_callback or on_event
        source = event_source if event_source is not None else self.event_source
        if source is None:
            source = await self._open_source(prompt, metadata, task_metadata)
        target = stream if stream is not None else self.stream
        return await self.consume_events(source, stream=target, callback=callback)

    async def stream_task(self, *args: Any, **kwargs: Any) -> UHPExecutionResult:
        """Compatibility alias for streaming task callers."""
        return await self.execute(*args, **kwargs)

    async def consume_stream(self, *args: Any, **kwargs: Any) -> UHPExecutionResult:
        """Compatibility alias for stream-oriented callers."""
        return await self.execute(*args, **kwargs)

    async def stream_execution(self, *args: Any, **kwargs: Any) -> UHPExecutionResult:
        """Explicit alias for callers that distinguish streaming execution."""
        return await self.execute(*args, **kwargs)

    async def run(self, *args: Any, **kwargs: Any) -> UHPExecutionResult:
        """Backend interface alias."""
        return await self.execute(*args, **kwargs)

    async def consume_events(
        self,
        source: Any,
        *,
        stream: Optional[ActiveStream] = None,
        callback: Optional[EventCallback] = None,
    ) -> UHPExecutionResult:
        """Translate one deterministic event source into Hermes events."""

        state = _StreamState()
        target = stream if stream is not None else self.stream
        source_iterator = self._as_async_iterator(source)
        try:
            async for raw_event in source_iterator:
                event = self._decode_event(raw_event)
                if event is None:
                    continue
                if state.terminal:
                    break
                await self._translate_event(event, state, target, callback)
                if state.terminal:
                    break
        except asyncio.CancelledError:
            if not state.terminal:
                await self._finish_cancelled(state, target, callback, "Hermes stream cancelled")
        except UHPBackendError as exc:
            if not state.terminal:
                await self._finish_failure(state, target, callback, str(exc))
        except Exception as exc:  # transport interruption is not successful completion
            logger.warning("UHP stream interrupted: %s", exc)
            if not state.terminal:
                await self._finish_failure(state, target, callback, f"UHP stream interrupted: {exc}")
        finally:
            close = getattr(source, "aclose", None)
            if close is not None:
                try:
                    result = close()
                    if inspect.isawaitable(result):
                        await result
                except Exception as exc:
                    logger.warning("Unable to close UHP event source: %s", exc)
                    if not state.terminal:
                        await self._finish_failure(
                            state, target, callback, f"UHP stream interrupted: {exc}"
                        )

        if not state.terminal:
            await self._finish_failure(
                state, target, callback, "UHP stream ended before a terminal completion frame"
            )
        return state.result()

    async def stream_events(
        self,
        source: Any,
        *,
        stream: Optional[ActiveStream] = None,
        callback: Optional[EventCallback] = None,
    ) -> UHPExecutionResult:
        """Compatibility alias for the event-consuming backend operation."""
        return await self.consume_events(source, stream=stream, callback=callback)

    async def cancel(self, session_id: Optional[str] = None) -> bool:
        """Request cancellation once for an active UHP session."""

        if not session_id:
            return False
        if session_id in self._cancelled_sessions:
            return True
        self._cancelled_sessions.add(session_id)
        if self.client is None:
            return True
        for name in ("cancel_session", "cancel_response", "cancel"):
            method = getattr(self.client, name, None)
            if method is None:
                continue
            result = self._call_with_supported_kwargs(method, session_id=session_id)
            if inspect.isawaitable(result):
                await result
            return True
        return True

    async def _open_source(
        self,
        prompt: str,
        metadata: Optional[Mapping[str, Any]],
        task_metadata: Mapping[str, Any],
    ) -> Any:
        if self.client is None:
            raise UHPBackendError("UHP event source was not provided")
        params = dict(task_metadata)
        params["metadata"] = dict(metadata or {})
        params["stream"] = True
        for name in (
            "stream_response",
            "stream_task",
            "stream_session_events",
            "stream_session",
            "stream_events",
            "events",
            "stream",
        ):
            method = getattr(self.client, name, None)
            if method is None:
                continue
            result = self._call_with_supported_kwargs(method, prompt, **params)
            return await result if inspect.isawaitable(result) else result
        raise UHPBackendError("UHP client does not expose a streaming event method")

    @staticmethod
    def _call_with_supported_kwargs(method: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
        try:
            signature = inspect.signature(method)
        except (TypeError, ValueError):
            return method(*args, **kwargs)
        if any(p.kind == inspect.Parameter.VAR_KEYWORD for p in signature.parameters.values()):
            return method(*args, **kwargs)
        accepted = {key: value for key, value in kwargs.items() if key in signature.parameters}
        return method(*args, **accepted)

    @staticmethod
    def _as_async_iterator(source: Any) -> AsyncIterable[Any]:
        if hasattr(source, "__aiter__"):
            return source

        async def adapt() -> AsyncIterable[Any]:
            for item in source:
                yield item

        return adapt()

    @staticmethod
    def _decode_event(raw_event: Any) -> Optional[Dict[str, Any]]:
        if raw_event is None:
            return None
        if isinstance(raw_event, (bytes, bytearray)):
            raw_event = raw_event.decode("utf-8")
        if isinstance(raw_event, str):
            frame = raw_event.strip()
            if not frame or frame.startswith(":"):
                return None
            if frame.lower() == "[done]":
                return None

            if frame.startswith("data:") and "\n" not in frame:
                frame = frame[5:].strip()
                if frame.lower() == "[done]":
                    return None
                try:
                    raw_event = json.loads(frame)
                except json.JSONDecodeError as exc:
                    raise UHPMalformedEventError(
                        f"Malformed UHP event JSON: {exc.msg}"
                    ) from exc
            else:
                try:
                    raw_event = json.loads(frame)
                except json.JSONDecodeError:
                    data_lines = []
                    event_name = None
                    for line in frame.splitlines():
                        line = line.strip()
                        if not line or line.startswith(":"):
                            continue
                        if line.startswith("event:"):
                            event_name = line[6:].strip()
                        elif line.startswith("data:"):
                            data_lines.append(line[5:].lstrip())
                        else:
                            raise UHPMalformedEventError(
                                "Malformed UHP event frame: expected JSON or SSE data"
                            )
                    if data_lines:
                        payload = "\n".join(data_lines).strip()
                        if payload.lower() == "[done]":
                            return None
                        try:
                            raw_event = json.loads(payload)
                        except json.JSONDecodeError as exc:
                            raise UHPMalformedEventError(
                                f"Malformed UHP event JSON: {exc.msg}"
                            ) from exc
                    elif event_name:
                        raw_event = {"type": event_name}
                    else:
                        return None
                if event_name and isinstance(raw_event, Mapping) and "type" not in raw_event:
                    raw_event = {**raw_event, "type": event_name}
        if not isinstance(raw_event, Mapping):
            raise UHPMalformedEventError("UHP event frame must be a JSON object")
        event = dict(raw_event)
        event_type = event.get("type")
        if not isinstance(event_type, str) or not event_type.strip():
            raise UHPMalformedEventError("UHP event frame is missing a string 'type'")
        return event

    async def _translate_event(
        self,
        event: Dict[str, Any],
        state: "_StreamState",
        stream: Optional[ActiveStream],
        callback: Optional[EventCallback],
    ) -> None:
        event_type = event["type"]
        terminal_status = self._TERMINAL_TYPES.get(event_type)
        if terminal_status is not None:
            response = event.get("response")
            if response is not None and not isinstance(response, Mapping):
                raise UHPMalformedEventError("UHP terminal frame has a non-object response")
            response = dict(response or {})
            response_metadata = response.get("metadata")
            if response_metadata is not None and not isinstance(response_metadata, Mapping):
                raise UHPMalformedEventError("UHP terminal frame has non-object metadata")
            state.capture_response(response, event)
            if terminal_status == "cancelled" or response.get("status") in {"cancelled", "canceled"}:
                await self._finish_cancelled(state, stream, callback, _event_message(event, "UHP task cancelled"))
            elif terminal_status == "completed":
                result = event.get("result")
                if result is None and "result" in response:
                    result = response["result"]
                if result is None and isinstance(event.get("data"), Mapping):
                    result = event["data"].get("result", event["data"])
                if result is not None:
                    event = {**event, "result": result}
                await self._finish_success(state, stream, callback, event, response)
            else:
                await self._finish_failure(state, stream, callback, _event_message(event, "UHP task failed"))
            return

        if event_type in self._IGNORABLE_TYPES:
            if event_type == "response.output_item.added":
                item = event.get("item")
                if isinstance(item, Mapping) and item.get("type") == "function_call":
                    await self._emit_tool(state, stream, callback, dict(item))
            return

        if event_type in {
            "response.created",
            "response.in_progress",
            "response.status",
            "session.status",
            "session.progress",
            "status",
            "status_update",
            "status.update",
            "progress",
            "state",
        }:
            response = event.get("response")
            if response is not None and not isinstance(response, Mapping):
                raise UHPMalformedEventError(f"UHP {event_type} frame has a non-object response")
            status = event.get("status") or (response or {}).get("status") or event_type
            await self._emit(state, stream, callback, "metadata", {**event, "status": status})
            return

        if event_type in {"response.output_text.delta", "text", "text_delta", "output", "output_text"}:
            text = event.get("delta", event.get("text", event.get("output", event.get("content"))))
            if isinstance(text, Mapping):
                text = text.get("text", text.get("content"))
            if not isinstance(text, str):
                raise UHPMalformedEventError(f"UHP {event_type} frame is missing string text payload")
            state.text_seen = True
            await self._emit(state, stream, callback, "token", {"token": text, "metadata": event})
            return

        if event_type == "response.output_text.done":
            text = event.get("text")
            if text is not None and not isinstance(text, str):
                raise UHPMalformedEventError("UHP output_text.done frame has non-string text")
            if text and not state.text_seen:
                state.text_seen = True
                await self._emit(state, stream, callback, "token", {"token": text, "metadata": event})
            return

        if event_type in {"tool", "tool_call", "function_call", "response.function_call"}:
            payload = event.get("tool", event.get("function_call", event.get("data", event)))
            if not isinstance(payload, Mapping):
                raise UHPMalformedEventError("UHP tool frame payload must be an object")
            await self._emit_tool(state, stream, callback, dict(payload))
            return

        if event_type == "response.output_item.done":
            item = event.get("item")
            if not isinstance(item, Mapping):
                raise UHPMalformedEventError("UHP output_item.done frame is missing an item")
            if item.get("type") == "function_call_output":
                await self._emit(state, stream, callback, "function_result", {"result": dict(item)})
            elif item.get("type") == "function_call":
                await self._emit_tool(state, stream, callback, dict(item))
            return

        if event_type in {"error", "response.error"}:
            message = _event_message(event, "UHP reported an error")
            await self._emit(state, stream, callback, "error", {"error": message, "errorCode": event.get("code", "UHP_ERROR")})
            return

        # Unknown extension frames are explicitly forward-compatible and must not
        # end a valid stream or become user-visible output.

    async def _emit_tool(
        self,
        state: "_StreamState",
        stream: Optional[ActiveStream],
        callback: Optional[EventCallback],
        item: Dict[str, Any],
    ) -> None:
        identity = item.get("call_id") or item.get("id")
        if identity:
            identity = str(identity)
            if identity in state.tool_events:
                return
            state.tool_events.add(identity)
        arguments = item.get("arguments", {})
        if isinstance(arguments, str):
            try:
                arguments = json.loads(arguments) if arguments else {}
            except json.JSONDecodeError:
                arguments = {"raw": arguments}
        await self._emit(
            state,
            stream,
            callback,
            "function_call",
            {"function": item.get("name", ""), "arguments": arguments, "tool": item},
        )

    async def _emit(
        self,
        state: "_StreamState",
        stream: Optional[ActiveStream],
        callback: Optional[EventCallback],
        event_type: str,
        data: Dict[str, Any],
    ) -> None:
        event = {"type": event_type, "data": data}
        if callback is not None:
            result = callback(event)
            if inspect.isawaitable(result):
                await result
        if stream is None:
            return
        if event_type == "token":
            await stream.send_token(data["token"], data.get("metadata"))
        elif event_type == "metadata":
            await stream.send_metadata(data)
        elif event_type == "function_call":
            await stream.send_function_call(data.get("function", ""), data.get("arguments", {}))
        elif event_type == "function_result":
            await stream.send_function_result(data.get("result", {}))
        elif event_type == "error":
            await stream.send_error(data["error"], data.get("errorCode"))

    async def _finish_success(
        self,
        state: "_StreamState",
        stream: Optional[ActiveStream],
        callback: Optional[EventCallback],
        event: Dict[str, Any],
        response: Dict[str, Any],
    ) -> None:
        if state.terminal:
            return
        state.terminal = True
        state.success = True
        state.status = "completed"
        state.result_data = event.get("result", response)
        state.metadata.update(response.get("metadata") or {})
        state.metadata.update({k: v for k, v in event.items() if k not in {"type", "response", "result"}})
        final_metadata = {"result": state.result_data, **state.metadata}
        await self._emit(state, stream, callback, "completed", final_metadata)
        if stream is not None:
            await stream.complete(final_metadata)

    async def _finish_failure(
        self,
        state: "_StreamState",
        stream: Optional[ActiveStream],
        callback: Optional[EventCallback],
        message: str,
    ) -> None:
        if state.terminal:
            return
        state.terminal = True
        state.error_message = message
        state.status = "failed"
        await self._emit(state, stream, callback, "error", {"error": message, "errorCode": "UHP_ERROR"})

    async def _finish_cancelled(
        self,
        state: "_StreamState",
        stream: Optional[ActiveStream],
        callback: Optional[EventCallback],
        message: str,
    ) -> None:
        if state.terminal:
            return
        state.terminal = True
        state.cancelled = True
        state.status = "cancelled"
        state.error_message = message
        await self._emit(state, stream, callback, "error", {"error": message, "errorCode": "CANCELLED"})


@dataclass
class _StreamState:
    terminal: bool = False
    success: bool = False
    cancelled: bool = False
    status: str = "failed"
    error_message: Optional[str] = None
    result_data: Any = None
    session_id: Optional[str] = None
    response_id: Optional[str] = None
    metadata: Dict[str, Any] = field(default_factory=dict)
    usage: Optional[Dict[str, Any]] = None
    text_seen: bool = False
    tool_events: set[str] = field(default_factory=set)

    def capture_response(self, response: Mapping[str, Any], event: Mapping[str, Any]) -> None:
        self.response_id = response.get("id") or event.get("response_id") or self.response_id
        meta = response.get("metadata")
        if isinstance(meta, Mapping):
            self.metadata.update(meta)
            self.session_id = meta.get("session_id") or self.session_id
        self.session_id = response.get("session_id") or event.get("session_id") or self.session_id
        usage = response.get("usage")
        if isinstance(usage, Mapping):
            self.usage = dict(usage)

    def result(self) -> UHPExecutionResult:
        return UHPExecutionResult(
            success=self.success,
            result_data=self.result_data,
            error_message=self.error_message,
            session_id=self.session_id,
            response_id=self.response_id,
            status=self.status,
            metadata=dict(self.metadata),
            usage=self.usage,
            cancelled=self.cancelled,
        )


def _event_message(event: Mapping[str, Any], fallback: str) -> str:
    for key in ("message", "error", "detail"):
        value = event.get(key)
        if isinstance(value, str) and value.strip():
            return value
        if isinstance(value, Mapping):
            nested = value.get("message")
            if isinstance(nested, str) and nested.strip():
                return nested
    response = event.get("response")
    if isinstance(response, Mapping):
        error = response.get("error")
        if isinstance(error, Mapping) and isinstance(error.get("message"), str):
            return error["message"]
    data = event.get("data")
    if isinstance(data, Mapping):
        message = data.get("message") or data.get("error") or data.get("detail")
        if isinstance(message, str) and message.strip():
            return message
        if isinstance(message, Mapping) and isinstance(message.get("message"), str):
            return message["message"]
    return fallback


__all__ = [
    "UHPBackend",
    "UHPBackendError",
    "UHPMalformedEventError",
    "UHPCancelledError",
    "UHPExecutionResult",
]
