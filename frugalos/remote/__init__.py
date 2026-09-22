"""Optional remote execution backends."""

from .copilot import CopilotClientProtocol, CopilotExecutor, CopilotExecutorProtocol

__all__ = [
    "CopilotClientProtocol",
    "CopilotExecutor",
    "CopilotExecutorProtocol",
]
