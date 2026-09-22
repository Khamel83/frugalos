from __future__ import annotations

import asyncio
import inspect
from dataclasses import dataclass
from enum import Enum
from typing import Any, Callable, Mapping


class ExecutionStatus(str, Enum):
    SUCCESS = "success"
    AUTHENTICATION_FAILED = "authentication_failed"
    ENTITLEMENT_FAILED = "entitlement_failed"
    TIMEOUT = "timeout"
    CANCELLED = "cancelled"
    INTERRUPTED = "interrupted"
    RESUME_UNSUPPORTED = "resume_unsupported"
    MALFORMED_OUTPUT = "malformed_output"
    TOOL_REJECTED = "tool_rejected"
    FAILED = "failed"


class CopilotError(Exception):
    """Base error returned for a failed Copilot lifecycle."""

    def __init__(self, message: str, *, session_id: str | None = None, cause: BaseException | None = None):
        super().__init__(message)
        self.session_id = session_id
        self.cause = cause


class CopilotAuthenticationError(CopilotError):
    pass


class CopilotEntitlementError(CopilotError):
    pass


class CopilotTimeoutError(CopilotError):
    pass


class CopilotCancellationError(CopilotError):
    pass


class CopilotInterruptedError(CopilotError):
    pass


class CopilotResumeUnsupportedError(CopilotError):
    pass


class CopilotMalformedOutputError(CopilotError):
    pass


class CopilotToolRejectionError(CopilotError):
    pass


@dataclass(frozen=True)
class CopilotExecutionResult:
    status: ExecutionStatus
    output: str | None = None
    session_id: str | None = None
    error: CopilotError | None = None
    resumed: bool = False

    @property
    def ok(self) -> bool:
        return self.status is ExecutionStatus.SUCCESS

    @property
    def successful(self) -> bool:
        return self.ok


class _CancellationRequested(Exception):
    pass


class CopilotExecutor:
    """Run a Copilot SDK request with an explicit, injectable lifecycle.

    ``sdk_factory`` may be a callable returning a client or an already-created
    client. The small adapter surface intentionally accepts the method names
    used by current Copilot SDKs (``create_session``, ``resume_session``,
    ``send_and_wait``, ``cancel``, and ``close``) while keeping tests independent
    of the SDK package.
    """

    def __init__(
        self,
        sdk_factory: Callable[[], Any] | Any | None = None,
        *,
        sdk: Any | None = None,
        timeout: float = 120.0,
        max_resume_attempts: int = 1,
    ) -> None:
        if sdk_factory is not None and sdk is not None:
            raise ValueError("provide sdk_factory or sdk, not both")
        if sdk_factory is None:
            sdk_factory = sdk
        if sdk_factory is None:
            raise ValueError("an SDK client or factory is required")
        if timeout <= 0:
            raise ValueError("timeout must be positive")
        if max_resume_attempts < 0:
            raise ValueError("max_resume_attempts cannot be negative")
        self._sdk_factory = sdk_factory
        self.timeout = timeout
        self.max_resume_attempts = max_resume_attempts
        self._client: Any | None = None
        self._client_resource: Any | None = None
        self._session: Any | None = None
        self._active_task: asyncio.Task[Any] | None = None
        self._entered: list[Any] = []
    async def execute(
        self,
        prompt: str,
        *,
        session_id: str | None = None,
        cancellation_event: asyncio.Event | None = None,
        timeout: float | None = None,
    ) -> CopilotExecutionResult:
        """Execute a prompt and return a typed terminal result.

        A task-level ``CancelledError`` is deliberately re-raised after the
        SDK is cancelled and resources are closed. Callers that need a result
        instead can set ``cancellation_event``.
        """
        request_timeout = self.timeout if timeout is None else timeout
        if request_timeout <= 0:
            raise ValueError("timeout must be positive")

        self._reset_state()
        recorded_session_id = session_id
        resumed = False
        try:
            async with asyncio.timeout(request_timeout):
                await self._open_client()
                if session_id is not None:
                    self._session = await self._resume_session(session_id)
                    self._session_resources.append(self._session)
                else:
                    self._session = await self._create_session()
                    self._session_resources.append(self._session)
                await self._check_cancellation(cancellation_event)
                recorded_session_id = (
                    self._session_id(self._session)
                    or self._session_id(self._client)
                    or session_id
                )

                attempt = 0
                while True:
                    try:
                        value = await self._invoke(prompt, cancellation_event)
                        output = self._normalise_output(value, recorded_session_id)
                        return CopilotExecutionResult(
                            status=ExecutionStatus.SUCCESS,
                            output=output,
                            session_id=recorded_session_id,
                            resumed=resumed,
                        )
                    except _CancellationRequested as exc:
                        error = CopilotCancellationError(
                            "Copilot request cancelled",
                            session_id=recorded_session_id,
                            cause=exc,
                        )
                        return CopilotExecutionResult(
                            status=ExecutionStatus.CANCELLED,
                            session_id=recorded_session_id,
                            error=error,
                            resumed=resumed,
                        )
                    except asyncio.CancelledError:
                        await self._cancel_active_operation()
                        raise
                    except CopilotResumeUnsupportedError as exc:
                        return self._failure(ExecutionStatus.RESUME_UNSUPPORTED, exc, recorded_session_id, resumed)
                    except BaseException as exc:
                        kind = self._error_kind(exc)
                        if recorded_session_id is None:
                            recorded_session_id = self._session_id(exc)
                        if kind == "interrupted":
                            if recorded_session_id is None:
                                error = CopilotInterruptedError(
                                    "Copilot request was interrupted without a resumable session",
                                    cause=exc,
                                )
                                return self._failure(ExecutionStatus.INTERRUPTED, error, None, resumed)
                            if attempt >= self.max_resume_attempts:
                                error = CopilotInterruptedError(
                                    "Copilot request remained interrupted after resume attempts",
                                    session_id=recorded_session_id,
                                    cause=exc,
                                )
                                return self._failure(ExecutionStatus.INTERRUPTED, error, recorded_session_id, resumed)
                            attempt += 1
                            try:
                                self._session = await self._resume_session(recorded_session_id)
                                self._session_resources.append(self._session)
                            except CopilotResumeUnsupportedError as resume_error:
                                return self._failure(
                                    ExecutionStatus.RESUME_UNSUPPORTED,
                                    resume_error,
                                    recorded_session_id,
                                    resumed,
                                )
                            resumed = True
                            continue

                        result = self._result_for_exception(exc, recorded_session_id, resumed)
                        return result
        except asyncio.TimeoutError as exc:
            await self._request_sdk_cancel()
            await self._cancel_active_operation()
            error = CopilotTimeoutError(
                f"Copilot request exceeded {request_timeout:g}s timeout",
                session_id=recorded_session_id,
                cause=exc,
            )
            return self._failure(ExecutionStatus.TIMEOUT, error, recorded_session_id, resumed)
        except asyncio.CancelledError:
            await self._request_sdk_cancel()
            await self._cancel_active_operation()
            raise
        except BaseException as exc:
            result = self._result_for_exception(exc, recorded_session_id, resumed)
            return result
        finally:
            await self._cleanup()

    async def run(self, prompt: str, **kwargs: Any) -> CopilotExecutionResult:
        """Alias for runners that call executors using ``run``."""
        return await self.execute(prompt, **kwargs)
    def _reset_state(self) -> None:
        self._client = None
        self._client_resource = None
        self._session = None
        self._session_resources: list[Any] = []
        self._active_task = None
        self._entered = []

    async def _open_client(self) -> None:
        client = self._sdk_factory() if callable(self._sdk_factory) else self._sdk_factory
        client = await self._resolve(client)
        self._client_resource = client
        if hasattr(client, "__aenter__"):
            entered = await self._resolve(client.__aenter__())
            self._entered.append(client)
            if entered is not None:
                client = entered
        self._client = client
        started = await self._call_named(client, ("start", "connect"), required=False)
        if started is not None:
            self._client = started

    async def _create_session(self) -> Any:
        session = await self._call_named(
            self._client,
            ("create_session", "new_session", "start_session", "session"),
            required=False,
        )
        return self._client if session is None else session

    async def _resume_session(self, session_id: str) -> Any:
        method = self._find_method(self._client, ("resume_session", "resume", "load_session"))
        if method is None:
            method = self._find_method(self._session, ("resume_session", "resume", "load_session"))
        if method is None:
            raise CopilotResumeUnsupportedError(
                "Copilot SDK does not support session resume",
                session_id=session_id,
            )
        try:
            resumed = await self._call_with_session_id(method, session_id)
        except BaseException as exc:
            if self._looks_like_unsupported_resume(exc):
                raise CopilotResumeUnsupportedError(
                    "Copilot SDK does not support session resume",
                    session_id=session_id,
                    cause=exc,
                ) from exc
            raise
        return self._client if resumed is None else resumed
    async def _check_cancellation(self, cancellation_event: asyncio.Event | None) -> None:
        if cancellation_event is not None and cancellation_event.is_set():
            await self._request_sdk_cancel()
            raise _CancellationRequested


    async def _invoke(self, prompt: str, cancellation_event: asyncio.Event | None) -> Any:
        target = self._session if self._session is not None else self._client
        method = self._find_method(target, ("run", "execute", "send_and_wait", "send", "prompt"))
        if method is None:
            raise RuntimeError("Copilot SDK session has no request method")

        operation = asyncio.create_task(self._call_with_prompt(method, prompt))
        self._active_task = operation
        if cancellation_event is None:
            try:
                return await operation
            except asyncio.CancelledError:
                # asyncio.timeout() and runner task cancellation cancel this
                # waiter, not the SDK task. Stop both explicitly before re-raising.
                await self._request_sdk_cancel()
                if not operation.done():
                    operation.cancel()
                    await self._swallow_cancel(operation)
                raise
            finally:
                self._active_task = None


        watcher = asyncio.create_task(cancellation_event.wait())
        try:
            done, _ = await asyncio.wait((operation, watcher), return_when=asyncio.FIRST_COMPLETED)
            if watcher in done and not operation.done():
                await self._cancel_active_operation()
                operation.cancel()
                await self._swallow_cancel(operation)
                raise _CancellationRequested
            return await operation
        except asyncio.CancelledError:
            # asyncio.timeout() and runner task cancellation cancel this
            # waiter, not the SDK task. Stop both explicitly before re-raising.
            await self._request_sdk_cancel()
            if not operation.done():
                operation.cancel()
                await self._swallow_cancel(operation)
            raise
        finally:
            watcher.cancel()
            await self._swallow_cancel(watcher)
            if self._active_task is operation:
                self._active_task = None



    async def _cancel_active_operation(self) -> None:
        operation = self._active_task
        if operation is None:
            return
        await self._request_sdk_cancel()
        if not operation.done() and operation is not asyncio.current_task():
            operation.cancel()
            await self._swallow_cancel(operation)
        self._active_task = None

    async def _request_sdk_cancel(self) -> None:
        seen: set[int] = set()
        for target in (self._session, self._client, self._client_resource):
            if target is None or id(target) in seen:
                continue
            seen.add(id(target))
            try:
                await self._call_named(
                    target,
                    ("cancel", "interrupt", "abort", "stop"),
                    required=False,
                )
            except BaseException:
                # Cleanup must continue if an SDK cancellation hook fails.
                pass

    async def _cleanup(self) -> None:
        try:
            await self._cancel_active_operation()
        except BaseException:
            pass
        resources = []
        for resource in (
            *self._session_resources,
            self._session,
            self._client,
            self._client_resource,
            *self._entered,
        ):
            if resource is not None and all(resource is not existing for existing in resources):
                resources.append(resource)
        processes = self._find_processes(resources)

        for process in processes:
            await self._stop_process(process)
        for resource in resources:
            try:
                await self._call_named(resource, ("close", "shutdown", "disconnect", "destroy"), required=False)
            except BaseException:
                pass
        for entered in reversed(self._entered):
            exit_method = getattr(entered, "__aexit__", None)
            if exit_method is not None:
                try:
                    await self._resolve(exit_method(None, None, None))
                except BaseException:
                    pass
        self._reset_state()

    @staticmethod
    async def _stop_process(process: Any) -> None:
        try:
            await CopilotExecutor._call_method(getattr(process, "terminate", None))
        except BaseException:
            pass
        try:
            await CopilotExecutor._call_method(getattr(process, "wait", None), timeout=1)
        except BaseException:
            pass
        try:
            poll = getattr(process, "poll", None)
            running = poll is None or poll() is None
            if running:
                await CopilotExecutor._call_method(getattr(process, "kill", None))
                await CopilotExecutor._call_method(getattr(process, "wait", None), timeout=1)
        except BaseException:
            pass

    @staticmethod
    def _find_processes(resources: list[Any]) -> list[Any]:
        processes: list[Any] = []
        for resource in resources:
            for name in ("process", "child_process", "child", "proc"):
                process = getattr(resource, name, None)
                if process is not None and all(process is not existing for existing in processes):
                    processes.append(process)
        return processes

    @classmethod
    async def _call_named(cls, target: Any, names: tuple[str, ...], *, required: bool) -> Any:
        method = cls._find_method(target, names)
        if method is None:
            if required:
                raise RuntimeError(f"SDK object has none of: {', '.join(names)}")
            return None
        return await cls._call_method(method)

    @staticmethod
    def _find_method(target: Any, names: tuple[str, ...]) -> Any | None:
        if target is None:
            return None
        for name in names:
            method = getattr(target, name, None)
            if callable(method):
                return method
        return None

    @classmethod
    async def _call_with_prompt(cls, method: Any, prompt: str) -> Any:
        try:
            return await cls._resolve(method(prompt))
        except TypeError as positional_error:
            try:
                return await cls._resolve(method(prompt=prompt))
            except TypeError:
                raise positional_error

    @classmethod
    async def _call_with_session_id(cls, method: Any, session_id: str) -> Any:
        try:
            return await cls._resolve(method(session_id))
        except TypeError as positional_error:
            try:
                return await cls._resolve(method(session_id=session_id))
            except TypeError:
                raise positional_error

    @staticmethod
    async def _call_method(method: Any, **kwargs: Any) -> Any:
        if method is None:
            return None
        if kwargs:
            try:
                value = method(**kwargs)
            except TypeError:
                value = method()
        else:
            value = method()
        return await CopilotExecutor._resolve(value)

    @staticmethod
    async def _resolve(value: Any) -> Any:
        if inspect.isawaitable(value):
            return await value
        return value

    @staticmethod
    async def _swallow_cancel(task: asyncio.Task[Any]) -> None:
        if not task.done():
            return
        try:
            task.result()
        except BaseException:
            pass

    @staticmethod
    def _session_id(session: Any) -> str | None:
        if isinstance(session, Mapping):
            value = session.get("session_id") or session.get("id")
        else:
            value = getattr(session, "session_id", None) or getattr(session, "id", None)
            if value is None:
                getter = getattr(session, "get_session_id", None)
                if callable(getter):
                    value = getter()
        return str(value) if value is not None else None

    @staticmethod
    def _normalise_output(value: Any, session_id: str | None) -> str:
        if isinstance(value, bytes):
            value = value.decode("utf-8", errors="replace")
        if isinstance(value, Mapping):
            for key in ("output", "result", "content", "text"):
                if isinstance(value.get(key), str):
                    value = value[key]
                    break
        if not isinstance(value, str) or not value.strip():
            raise CopilotMalformedOutputError(
                "Copilot SDK returned malformed output",
                session_id=session_id,
            )
        return value

    @staticmethod
    def _looks_like_unsupported_resume(error: BaseException) -> bool:
        if isinstance(error, (NotImplementedError, AttributeError)):
            return True
        name = type(error).__name__.lower()
        text = str(error).lower()
        return (
            "resume" in name or "resume" in text
        ) and any(token in name or token in text for token in ("unsupported", "not implemented", "unavailable", "not supported"))

    @staticmethod
    def _error_kind(error: BaseException) -> str:
        if isinstance(error, _CancellationRequested):
            return "cancelled"
        if isinstance(error, CopilotMalformedOutputError):
            return "malformed_output"
        if isinstance(error, CopilotToolRejectionError):
            return "tool_rejected"
        if isinstance(error, CopilotAuthenticationError):
            return "authentication"
        if isinstance(error, CopilotEntitlementError):
            return "entitlement"
        name = type(error).__name__.lower()
        text = str(error).lower()
        if any(
            token in name or token in text
            for token in ("entitlement", "entitled", "subscription", "license", "quota", "billing")
        ):
            return "entitlement"
        if any(
            token in name or token in text
            for token in (
                "auth",
                "unauthorized",
                "forbidden",
                "credential",
                "token expired",
                "invalid token",
                "401",
                "login",
            )
        ):
            return "authentication"
        if (
            CopilotExecutor._looks_like_unsupported_resume(error)
            and ("resume" in name or "resume" in text)
        ):
            return "resume_unsupported"
        if "tool" in name or ("tool" in text and any(token in text for token in ("reject", "deny", "refus"))):
            return "tool_rejected"
        if isinstance(error, (ConnectionError, BrokenPipeError, EOFError)) or any(
            token in name or token in text for token in ("interrupted", "connectionreset", "disconnected", "transient")
        ):
            return "interrupted"
        return "failed"

    def _result_for_exception(
        self,
        error: BaseException,
        session_id: str | None,
        resumed: bool,
    ) -> CopilotExecutionResult:
        kind = self._error_kind(error)
        status_by_kind = {
            "authentication": (ExecutionStatus.AUTHENTICATION_FAILED, CopilotAuthenticationError),
            "entitlement": (ExecutionStatus.ENTITLEMENT_FAILED, CopilotEntitlementError),
            "timeout": (ExecutionStatus.TIMEOUT, CopilotTimeoutError),
            "cancelled": (ExecutionStatus.CANCELLED, CopilotCancellationError),
            "interrupted": (ExecutionStatus.INTERRUPTED, CopilotInterruptedError),
            "resume_unsupported": (ExecutionStatus.RESUME_UNSUPPORTED, CopilotResumeUnsupportedError),
            "malformed_output": (ExecutionStatus.MALFORMED_OUTPUT, CopilotMalformedOutputError),
            "tool_rejected": (ExecutionStatus.TOOL_REJECTED, CopilotToolRejectionError),
        }
        status, error_type = status_by_kind.get(kind, (ExecutionStatus.FAILED, CopilotError))
        typed = error if isinstance(error, CopilotError) else error_type(str(error), session_id=session_id, cause=error)
        return self._failure(status, typed, session_id, resumed)

    @staticmethod
    def _failure(
        status: ExecutionStatus,
        error: CopilotError,
        session_id: str | None,
        resumed: bool,
    ) -> CopilotExecutionResult:
        return CopilotExecutionResult(status=status, session_id=session_id, error=error, resumed=resumed)
