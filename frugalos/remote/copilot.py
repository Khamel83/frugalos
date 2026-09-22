from __future__ import annotations

import asyncio
import inspect
from typing import Any, Callable, Mapping, Protocol, runtime_checkable


@runtime_checkable
class CopilotClientProtocol(Protocol):
    """Small client contract used by the executor, independent of the SDK."""

    def complete(
        self,
        prompt: str,
        *,
        model: str,
        temperature: float,
    ) -> str:
        """Return one completed response for ``prompt``."""


@runtime_checkable
class CopilotExecutorProtocol(Protocol):
    """Runner-facing contract for a Copilot-capable backend."""

    def execute(self, prompt: str, model_cfg: Mapping[str, Any]) -> str:
        """Execute one prompt using the configured remote model."""


ClientFactory = Callable[[], CopilotClientProtocol]


def _run_awaitable(value: Any) -> Any:
    if not inspect.isawaitable(value):
        return value
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(value)
    raise RuntimeError("Copilot executor cannot run async SDK calls inside an active event loop")


async def _maybe_await(value: Any) -> Any:
    return await value if inspect.isawaitable(value) else value


def _response_text(value: Any) -> str:
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, Mapping):
        for key in ("content", "text", "response", "output", "data"):
            if key in value and value[key] is not None:
                return _response_text(value[key])
    for attribute in ("content", "text", "response", "output", "data"):
        nested = getattr(value, attribute, None)
        if nested is not None:
            return _response_text(nested)
    raise TypeError("Copilot SDK returned a response without text content")



class _SdkCopilotClient:
    """Adapt the optional SDK object to the narrow executor client contract."""

    def __init__(self, client: Any) -> None:
        self._client = client
        self._started = False

    def complete(self, prompt: str, *, model: str, temperature: float) -> str:
        for method_name in ("complete", "run", "chat"):
            method = getattr(self._client, method_name, None)
            if method is None:
                continue
            result = method(prompt, model=model, temperature=temperature)
            return _response_text(_run_awaitable(result))

        create_session = getattr(self._client, "create_session", None)
        if create_session is None:
            raise RuntimeError(
                "Installed Copilot SDK does not expose a supported completion method"
            )
        return _response_text(
            _run_awaitable(
                self._complete_with_session(create_session, prompt, model, temperature)
            )
        )

    async def _complete_with_session(
        self,
        create_session: Callable[..., Any],
        prompt: str,
        model: str,
        temperature: float,
    ) -> Any:
        if not self._started:
            start = getattr(self._client, "start", None)
            if start is not None:
                await _maybe_await(start())
            self._started = True
        session = await _maybe_await(
            create_session({"model": model, "temperature": temperature})
        )
        send = getattr(session, "send_and_wait", None) or getattr(session, "send", None)
        if send is None:
            raise RuntimeError("Copilot SDK session cannot send a prompt")
        return await _maybe_await(send({"prompt": prompt}))


def _default_client_factory() -> CopilotClientProtocol:
    """Load and construct the SDK only after routing has selected Copilot."""

    try:
        from copilot import CopilotClient
    except ImportError as exc:
        raise RuntimeError(
            "Copilot execution requires the optional 'copilot' dependency; "
            "install frugalos[copilot]"
        ) from exc
    return _SdkCopilotClient(CopilotClient())


class CopilotExecutor:
    """Typed, lazy executor with an injectable SDK boundary."""

    def __init__(
        self,
        client: CopilotClientProtocol | None = None,
        client_factory: ClientFactory | None = None,
    ) -> None:
        if client is not None and client_factory is not None:
            raise ValueError("pass either client or client_factory, not both")
        self._client = client
        self._client_factory = client_factory or _default_client_factory

    def execute(self, prompt: str, model_cfg: Mapping[str, Any]) -> str:
        if self._client is None:
            self._client = self._client_factory()
        return self._client.complete(
            prompt,
            model=str(model_cfg.get("name", "")),
            temperature=float(model_cfg.get("temp", 0.2)),
        )
