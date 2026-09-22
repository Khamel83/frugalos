"""Session-based UHP execution for Hermes.

The backend deliberately keeps the UHP client small and injectable.  A client
must provide ``create_session``, ``submit_task``, ``stream_events``,
``cancel_session``, and ``close_session`` methods.  Tests and deployments can
supply transports without changing lifecycle or cancellation behavior here.
"""

from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass
from typing import Any, Callable, Dict, Optional

from ..local_execution import FrugalOSResult

logger = logging.getLogger(__name__)


class UHPTaskCancelled(Exception):
    """Internal control-flow exception for a cancelled UHP execution."""


@dataclass
class _Execution:
    job_id: str
    session_id: Optional[str] = None
    stream: Any = None
    cancelled: bool = False
    terminal: bool = False
    cancel_sent: bool = False
    stream_closed: bool = False
    session_closed: bool = False


class UHPBackend:
    """Execute Hermes tasks through a session-based UHP client.

    ``execute`` is synchronous to match Hermes' existing local execution API.
    ``cancel`` may safely be called from another thread while ``execute`` is
    consuming the event stream.
    """

    def __init__(self, client: Any):
        self.client = client
        self._lock = threading.RLock()
        self._active: Dict[str, _Execution] = {}

    def execute(
        self,
        prompt: str,
        job_id: Any,
        *,
        metadata: Optional[Dict[str, Any]] = None,
        on_event: Optional[Callable[[Dict[str, Any]], None]] = None,
    ) -> FrugalOSResult:
        """Run one task and normalize UHP terminal frames to Hermes results."""
        key = str(job_id)
        state = _Execution(job_id=key)
        with self._lock:
            self._active[key] = state

        started = time.monotonic()
        try:
            with self._lock:
                if state.cancelled:
                    raise UHPTaskCancelled()

            session = self.client.create_session(metadata or {})
            session_id = self._session_id(session)
            if not session_id:
                raise RuntimeError("UHP create_session response omitted session_id")

            with self._lock:
                state.session_id = session_id
                cancelled = state.cancelled
            if cancelled:
                self._request_cancel(state, session_id)
                raise UHPTaskCancelled()

            self.client.submit_task(session_id, prompt, metadata or {})
            stream = self.client.stream_events(session_id)
            with self._lock:
                state.stream = stream
                cancelled = state.cancelled
            if cancelled:
                raise UHPTaskCancelled()

            output = []
            for frame in stream:
                with self._lock:
                    if state.cancelled:
                        raise UHPTaskCancelled()
                    if state.terminal:
                        break

                event = self._normalize_frame(frame)
                if event is None:
                    raise RuntimeError("Malformed UHP event frame")
                event_type = event["type"]

                if event_type in {"keepalive", "ignored"}:
                    continue
                if on_event is not None:
                    on_event(event)

                if event_type in {"output", "text", "message"}:
                    value = event.get("text", event.get("output", event.get("data", "")))
                    if value is not None:
                        output.append(str(value))
                    continue
                if event_type == "status":
                    continue
                if event_type == "cancelled":
                    raise UHPTaskCancelled()
                if event_type == "failure":
                    with self._lock:
                        if state.cancelled:
                            raise UHPTaskCancelled()
                        state.terminal = True
                    raise RuntimeError(str(event.get("error") or event.get("message") or "UHP task failed"))
                if event_type == "completed":
                    with self._lock:
                        if state.cancelled:
                            raise UHPTaskCancelled()
                        state.terminal = True
                    result = event.get("result", event.get("output"))
                    if result is None and output:
                        result = "".join(output)
                    return FrugalOSResult(
                        success=True,
                        job_id=key,
                        result_data=result,
                        execution_time_ms=self._elapsed_ms(started),
                        backend_used="uhp",
                    )

            raise RuntimeError("UHP event stream ended without a terminal frame")
        except UHPTaskCancelled:
            with self._lock:
                state.cancelled = True
                state.terminal = True
            return FrugalOSResult(
                success=False,
                job_id=key,
                error_message="Task cancelled",
                execution_time_ms=self._elapsed_ms(started),
                backend_used="uhp",
                cancelled=True,
            )
        except Exception as exc:
            with self._lock:
                cancelled = state.cancelled
                state.terminal = True
            if cancelled:
                return FrugalOSResult(
                    success=False,
                    job_id=key,
                    error_message="Task cancelled",
                    execution_time_ms=self._elapsed_ms(started),
                    backend_used="uhp",
                    cancelled=True,
                )
            logger.debug("UHP execution failed for %s: %s", key, exc)
            return FrugalOSResult(
                success=False,
                job_id=key,
                error_message=str(exc),
                execution_time_ms=self._elapsed_ms(started),
                backend_used="uhp",
            )
        finally:
            self._cleanup(key, state)

    def cancel(self, job_id: Any) -> bool:
        """Cancel an active task; repeated calls never repeat remote cancel."""
        key = str(job_id)
        with self._lock:
            state = self._active.get(key)
            if state is None:
                return False
            if state.terminal:
                return True
            state.cancelled = True
            session_id = state.session_id
            stream = state.stream

        if session_id:
            self._request_cancel(state, session_id)
        self._close_stream(state, stream)
        if session_id:
            self._close_session(state, session_id)
        return True

    def _request_cancel(self, state: _Execution, session_id: str) -> None:
        with self._lock:
            if state.cancel_sent:
                return
            state.cancel_sent = True
        try:
            self.client.cancel_session(session_id)
        except Exception as exc:
            logger.debug("UHP cancellation failed for %s: %s", state.job_id, exc)

    cancel_task = cancel
    cancel_job = cancel

    def _cleanup(self, key: str, state: _Execution) -> None:
        with self._lock:
            stream = state.stream
            session_id = state.session_id
        self._close_stream(state, stream)
        if session_id:
            self._close_session(state, session_id)
        with self._lock:
            self._active.pop(key, None)

    def _close_stream(self, state: _Execution, stream: Any) -> None:
        if stream is None:
            return
        with self._lock:
            if state.stream_closed:
                return
            state.stream_closed = True
        close = getattr(stream, "close", None)
        if close is None:
            close = getattr(stream, "aclose", None)
        if close is not None:
            try:
                close()
            except Exception:
                logger.debug("Failed to close UHP event stream", exc_info=True)

    def _close_session(self, state: _Execution, session_id: str) -> None:
        with self._lock:
            if state.session_closed:
                return
            state.session_closed = True
        close = getattr(self.client, "close_session", None)
        if close is not None:
            try:
                close(session_id)
            except Exception:
                logger.debug("Failed to close UHP session %s", session_id, exc_info=True)

    @staticmethod
    def _session_id(session: Any) -> Optional[str]:
        if isinstance(session, str):
            return session
        if isinstance(session, dict):
            value = session.get("session_id", session.get("id"))
            return str(value) if value is not None else None
        value = getattr(session, "session_id", getattr(session, "id", None))
        return str(value) if value is not None else None

    @staticmethod
    def _normalize_frame(frame: Any) -> Optional[Dict[str, Any]]:
        if not isinstance(frame, dict):
            return None
        raw_type = frame.get("type", frame.get("event", frame.get("kind")))
        if raw_type is None:
            return None
        raw_type = str(raw_type).lower()
        aliases = {
            "complete": "completed",
            "completion": "completed",
            "done": "completed",
            "error": "failure",
            "failed": "failure",
            "failure": "failure",
            "cancel": "cancelled",
            "canceled": "cancelled",
            "cancelled": "cancelled",
            "keep_alive": "keepalive",
            "heartbeat": "keepalive",
            "chunk": "text",
        }
        normalized = dict(frame)
        normalized["type"] = aliases.get(raw_type, raw_type)
        return normalized

    @staticmethod
    def _elapsed_ms(started: float) -> int:
        return int((time.monotonic() - started) * 1000)

    def active_session(self, job_id: Any) -> Optional[str]:
        """Return the active session id, primarily for cancellation wiring."""
        with self._lock:
            state = self._active.get(str(job_id))
            return state.session_id if state else None
