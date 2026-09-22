"""Policy-bound host tools for repository jobs.

The module deliberately exposes plain Python values at its boundary.  A Copilot
(or other agent) adapter can translate SDK tool requests into ``execute`` calls
without leaking SDK types into the runner.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import os
from pathlib import Path
from typing import Any, Iterable, Mapping


FILE_TOOLS = frozenset({"read_file", "write_file", "edit_file", "apply_patch"})


@dataclass(frozen=True)
class ExecutionFailure:
    """Serializable failure returned when a host operation is not allowed."""

    code: str
    message: str
    tool: str | None = None
    path: str | None = None
    details: Mapping[str, Any] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        return {
            "code": self.code,
            "message": self.message,
            "tool": self.tool,
            "path": self.path,
            "details": dict(self.details),
        }


@dataclass(frozen=True)
class ToolDecision:
    """Audit record for one tool and path authorization decision."""

    tool: str
    allowed: bool
    operation: str
    path: str | None
    reason: str

    def as_dict(self) -> dict[str, Any]:
        return {
            "tool": self.tool,
            "allowed": self.allowed,
            "operation": self.operation,
            "path": self.path,
            "reason": self.reason,
        }


@dataclass(frozen=True)
class ToolResult:
    """SDK-independent result for a host tool invocation."""

    ok: bool
    value: Any = None
    failure: ExecutionFailure | None = None
    decision: ToolDecision | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "value": self.value,
            "failure": self.failure.as_dict() if self.failure else None,
            "decision": self.decision.as_dict() if self.decision else None,
        }


class ToolExecutionError(RuntimeError):
    """Raised by the direct convenience methods for a denied operation."""

    def __init__(self, failure: ExecutionFailure):
        super().__init__(failure.message)
        self.failure = failure


class WorkspacePolicyError(ValueError):
    """Raised for an invalid workspace policy configuration."""


class WorkspacePolicy:
    """Canonical path policy rooted at one existing directory.

    Paths are accepted as relative paths, or as absolute paths already inside
    the canonical workspace.  ``..`` path components are rejected even when
    they would normalize back inside the workspace, making decisions explicit
    and auditable.  Resolution occurs before every filesystem operation, so a
    symlink that points outside the workspace is denied.
    """

    def __init__(
        self,
        workspace: str | os.PathLike[str],
        *,
        allowed_paths: Iterable[str | os.PathLike[str]] | None = None,
        allow_mutations: bool = True,
    ) -> None:
        configured = Path(workspace).expanduser()
        if not configured.exists() or not configured.is_dir():
            raise WorkspacePolicyError(f"workspace must be an existing directory: {workspace}")
        self.root = configured.resolve(strict=True)
        self.allow_mutations = bool(allow_mutations)

        self._allowed_paths: tuple[Path, ...] | None
        if allowed_paths is None:
            self._allowed_paths = None
        else:
            paths = []
            for item in allowed_paths:
                paths.append(self._resolve_configured_path(item))
            self._allowed_paths = tuple(paths)

    @property
    def allowed_paths(self) -> tuple[str, ...] | None:
        if self._allowed_paths is None:
            return None
        return tuple(str(path.relative_to(self.root)) for path in self._allowed_paths)

    def _resolve_configured_path(self, value: str | os.PathLike[str]) -> Path:
        raw = os.fsdecode(os.fspath(value))
        if not raw or "\x00" in raw:
            raise WorkspacePolicyError("workspace paths must be non-empty and NUL-free")
        path = Path(raw).expanduser()
        if any(part == ".." for part in path.parts):
            raise WorkspacePolicyError(f"allowed path contains traversal: {value}")
        resolved = path.resolve(strict=False) if path.is_absolute() else (self.root / path).resolve(strict=False)
        if not _is_within(resolved, self.root):
            raise WorkspacePolicyError(f"allowed path is outside workspace: {value}")
        return resolved

    def authorize(self, value: str | os.PathLike[str], *, mutation: bool = False) -> Path:
        """Return the canonical path or raise ``ToolExecutionError``."""

        raw = os.fsdecode(os.fspath(value))
        if not raw or "\x00" in raw:
            raise self._error("invalid_path", "path must be non-empty and NUL-free", raw)

        lexical = Path(raw).expanduser()
        if any(part == ".." for part in lexical.parts):
            raise self._error("path_traversal", "path traversal is not allowed", raw)

        candidate = lexical if lexical.is_absolute() else self.root / lexical
        try:
            resolved = candidate.resolve(strict=False)
        except RuntimeError as exc:
            raise self._error("symlink_loop", "path contains a symlink loop", raw) from exc
        if not _is_within(resolved, self.root):
            code = "symlink_escape" if not lexical.is_absolute() and _is_within(candidate, self.root) else "path_outside_workspace"
            raise self._error(code, "path resolves outside the workspace", raw)

        if self._allowed_paths is not None and not any(
            resolved == allowed or _is_within(resolved, allowed) for allowed in self._allowed_paths
        ):
            raise self._error("path_not_allowed", "path is not in the workspace path allowlist", raw)
        if mutation and not self.allow_mutations:
            raise self._error("mutation_denied", "workspace mutations are disabled", raw)
        return resolved

    def _error(self, code: str, message: str, path: str) -> ToolExecutionError:
        return ToolExecutionError(ExecutionFailure(code=code, message=message, path=path))


@dataclass(frozen=True)
class HostToolPolicy:
    """Job and deployment policy for host tools."""

    workspace: WorkspacePolicy
    allowed_tools: frozenset[str] = frozenset()

    @classmethod
    def from_mapping(
        cls,
        config: Mapping[str, Any],
        *,
        workspace: str | os.PathLike[str] | None = None,
    ) -> "HostToolPolicy":
        # Accept either the copilot section or the full policy document.
        copilot_config = config.get("copilot")
        if isinstance(copilot_config, Mapping):
            config = copilot_config

        nested_workspace = config.get("workspace")
        workspace_config = nested_workspace if isinstance(nested_workspace, Mapping) else {}
        root = workspace or (nested_workspace if isinstance(nested_workspace, (str, os.PathLike)) else None)
        root = root or workspace_config.get("root")
        tool_config = config.get("host_tools", config)
        if not isinstance(tool_config, Mapping):
            tool_config = {}
        if root is None:
            raise WorkspacePolicyError("host tool policy requires a workspace")
        tool_names = tool_config.get("allowed_tools", tool_config.get("tools", ()))
        if isinstance(tool_names, str):
            tool_names = (tool_names,)
        elif tool_names is None:
            tool_names = ()
        allowed_paths = workspace_config.get("allowed_paths", config.get("allowed_paths"))
        if isinstance(allowed_paths, (str, os.PathLike)):
            allowed_paths = (allowed_paths,)
        allow_mutations = tool_config.get("allow_mutations", config.get("allow_mutations", True))
        return cls(
            workspace=WorkspacePolicy(
                root,
                allowed_paths=allowed_paths,
                allow_mutations=bool(allow_mutations),
            ),
            allowed_tools=frozenset(str(tool) for tool in tool_names),
        )


class HostToolExecutor:
    """Execute only policy-approved file tools and record each decision."""

    def __init__(
        self,
        policy: HostToolPolicy,
        *,
        job_allowed_tools: Iterable[str] | None = None,
    ) -> None:
        self.policy = policy
        if isinstance(job_allowed_tools, str):
            job_allowed_tools = (job_allowed_tools,)
        self._job_allowed_tools = (
            None if job_allowed_tools is None else frozenset(str(tool) for tool in job_allowed_tools)
        )
        self._decisions: list[ToolDecision] = []

    @property
    def decisions(self) -> tuple[ToolDecision, ...]:
        return tuple(self._decisions)

    def audit_metadata(self) -> dict[str, Any]:
        """Return receipt-safe policy decisions without SDK objects."""
        return {
            "workspace": str(self.policy.workspace.root),
            "allowed_paths": list(self.policy.workspace.allowed_paths) if self.policy.workspace.allowed_paths is not None else None,
            "allow_mutations": self.policy.workspace.allow_mutations,
            "allowed_tools": sorted(self.policy.allowed_tools),
            "job_allowed_tools": sorted(self._job_allowed_tools) if self._job_allowed_tools is not None else None,
            "tool_decisions": [decision.as_dict() for decision in self._decisions],
        }

    def execute(self, tool: str, arguments: Mapping[str, Any] | None = None, **kwargs: Any) -> ToolResult:
        """Invoke a tool and return a structured result for both success and denial."""

        args = dict(arguments or {})
        args.update(kwargs)
        operation = tool
        requested_path = self._requested_path(args)
        if tool not in self.policy.allowed_tools:
            return self._denied(tool, operation, requested_path, "tool_not_allowed", "tool is not in the policy allowlist")
        if self._job_allowed_tools is not None and tool not in self._job_allowed_tools:
            return self._denied(tool, operation, requested_path, "tool_not_allowed", "tool is not in the job allowlist")
        if tool not in FILE_TOOLS:
            return self._denied(tool, operation, requested_path, "tool_not_allowed", "tool is not an exposed host tool")

        try:
            if tool == "read_file":
                path = self._required_path(args)
                canonical = self.policy.workspace.authorize(path)
                self._record(tool, True, operation, canonical, "allowed")
                if not canonical.is_file():
                    raise ToolExecutionError(ExecutionFailure("not_a_file", "path is not a regular file", tool, path))
                return ToolResult(True, canonical.read_text(), decision=self._decisions[-1])

            if tool in {"write_file", "edit_file"}:
                path = self._required_path(args)
                content = args.get("content")
                if not isinstance(content, str):
                    raise ToolExecutionError(ExecutionFailure("invalid_arguments", "content must be a string", tool, path))
                canonical = self.policy.workspace.authorize(path, mutation=True)
                self._record(tool, True, operation, canonical, "allowed")
                self._write(canonical, content)
                return ToolResult(True, {"path": str(canonical.relative_to(self.policy.workspace.root)), "bytes": len(content.encode())}, decision=self._decisions[-1])

            if tool == "apply_patch":
                patch = args.get("patch")
                if isinstance(args.get("path"), (str, os.PathLike)) and isinstance(args.get("content"), str):
                    patch = None
                    path = self._required_path(args)
                    canonical = self.policy.workspace.authorize(path, mutation=True)
                    self._record(tool, True, operation, canonical, "allowed")
                    self._write(canonical, args["content"])
                    return ToolResult(True, {"paths": [str(canonical.relative_to(self.policy.workspace.root))]}, decision=self._decisions[-1])
                if not isinstance(patch, str):
                    raise ToolExecutionError(ExecutionFailure("invalid_arguments", "patch must be a string", tool))
                return self._apply_unified_patch(patch)
        except ToolExecutionError as exc:
            decision = self._record(tool, False, operation, exc.failure.path, exc.failure.code)
            return ToolResult(False, failure=ExecutionFailure(
                code=exc.failure.code,
                message=exc.failure.message,
                tool=tool,
                path=exc.failure.path,
                details=exc.failure.details,
            ), decision=decision)
        except OSError as exc:
            decision = self._record(tool, False, operation, None, "filesystem_error")
            return ToolResult(
                False,
                failure=ExecutionFailure(
                    code="filesystem_error",
                    message=str(exc),
                    tool=tool,
                ),
                decision=decision,
            )

        return self._denied(tool, operation, None, "tool_not_allowed", "tool is not an exposed host tool")

    call = execute

    def read_file(self, path: str | os.PathLike[str]) -> str:
        result = self.execute("read_file", path=path)
        return self._unwrap(result)

    def write_file(self, path: str | os.PathLike[str], content: str) -> dict[str, Any]:
        result = self.execute("write_file", path=path, content=content)
        return self._unwrap(result)

    def edit_file(self, path: str | os.PathLike[str], content: str) -> dict[str, Any]:
        result = self.execute("edit_file", path=path, content=content)
        return self._unwrap(result)

    def apply_patch(self, patch: str) -> dict[str, Any]:
        result = self.execute("apply_patch", patch=patch)
        return self._unwrap(result)

    def _unwrap(self, result: ToolResult) -> Any:
        if not result.ok:
            raise ToolExecutionError(result.failure or ExecutionFailure("execution_failed", "host tool failed"))
        return result.value

    @staticmethod
    def _requested_path(args: Mapping[str, Any]) -> str | os.PathLike[str] | None:
        path = args.get("path")
        return path if isinstance(path, (str, os.PathLike)) else None

    def _required_path(self, args: Mapping[str, Any]) -> str | os.PathLike[str]:
        path = self._requested_path(args)
        if path is None:
            raise ToolExecutionError(ExecutionFailure("invalid_arguments", "path is required"))
        return path

    def _record(self, tool: str, allowed: bool, operation: str, path: Any, reason: str) -> ToolDecision:
        decision = ToolDecision(tool, allowed, operation, None if path is None else os.fspath(path), reason)
        self._decisions.append(decision)
        return decision

    def _denied(self, tool: str, operation: str, path: Any, code: str, message: str) -> ToolResult:
        decision = self._record(tool, False, operation, path, code)
        return ToolResult(
            False,
            failure=ExecutionFailure(code=code, message=message, tool=tool, path=None if path is None else os.fspath(path)),
            decision=decision,
        )

    @staticmethod
    def _write(path: Path, content: str) -> None:
        path.parent.mkdir(parents=False, exist_ok=True)
        path.write_text(content)

    def _apply_unified_patch(self, patch: str) -> ToolResult:
        files = _parse_patch(patch)
        if not files:
            raise ToolExecutionError(ExecutionFailure("invalid_patch", "patch contains no file changes", "apply_patch"))

        # Authorize and compute every change before writing any file.  A denied
        # second file therefore cannot leave the first file partially changed.
        prepared: list[tuple[Path, str, str]] = []
        for path_text, hunks in files:
            try:
                canonical = self.policy.workspace.authorize(path_text, mutation=True)
            except ToolExecutionError as exc:
                failure = ExecutionFailure(exc.failure.code, exc.failure.message, "apply_patch", path_text, exc.failure.details)
                decision = self._record("apply_patch", False, "apply_patch", path_text, failure.code)
                return ToolResult(False, failure=failure, decision=decision)
            self._record("apply_patch", True, "apply_patch", canonical, "allowed")
            current = canonical.read_text() if canonical.exists() else ""
            updated = _apply_hunks(current, hunks)
            prepared.append((canonical, path_text, updated))

        for canonical, _, updated in prepared:
            self._write(canonical, updated)
        return ToolResult(
            True,
            {"paths": [str(path.relative_to(self.policy.workspace.root)) for path, _, _ in prepared]},
            decision=self._decisions[-1],
        )


def _is_within(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
        return True
    except ValueError:
        return False


def _parse_patch(patch: str) -> list[tuple[str, list[list[str]]]]:
    lines = patch.splitlines(keepends=True)
    if any(line.startswith("*** Update File: ") or line.startswith("*** Add File: ") for line in lines):
        return _parse_begin_patch(lines)
    return _parse_unified_diff(lines)


def _parse_begin_patch(lines: list[str]) -> list[tuple[str, list[list[str]]]]:
    result: list[tuple[str, list[list[str]]]] = []
    index = 0
    while index < len(lines):
        marker = lines[index].rstrip("\n")
        if marker.startswith("*** Update File: ") or marker.startswith("*** Add File: "):
            path = marker.split(": ", 1)[1]
            index += 1
            hunks: list[list[str]] = []
            current: list[str] = []
            while index < len(lines) and not lines[index].startswith("*** "):
                line = lines[index]
                if line.startswith("@@") and current:
                    hunks.append(current)
                    current = []
                elif line.startswith("@@"):
                    pass
                else:
                    current.append(line)
                index += 1
            if current:
                hunks.append(current)
            result.append((path, hunks))
            continue
        index += 1
    return result


def _parse_unified_diff(lines: list[str]) -> list[tuple[str, list[list[str]]]]:
    result: list[tuple[str, list[list[str]]]] = []
    index = 0
    while index < len(lines):
        if not lines[index].startswith("--- "):
            index += 1
            continue
        index += 1
        if index >= len(lines) or not lines[index].startswith("+++ "):
            raise ToolExecutionError(ExecutionFailure("invalid_patch", "unified patch is missing its target", "apply_patch"))
        path = lines[index][4:].strip().split("\t", 1)[0]
        if path.startswith("b/"):
            path = path[2:]
        index += 1
        hunks: list[list[str]] = []
        current: list[str] | None = None
        while index < len(lines) and not lines[index].startswith("--- "):
            if lines[index].startswith("@@"):
                if current is not None:
                    hunks.append(current)
                current = []
            elif current is not None and (lines[index].startswith((" ", "+", "-"))):
                current.append(lines[index])
            index += 1
        if current is not None:
            hunks.append(current)
        result.append((path, hunks))
    return result


def _apply_hunks(current: str, hunks: list[list[str]]) -> str:
    lines = current.splitlines(keepends=True)
    for hunk in hunks:
        old = [line[1:] for line in hunk if line.startswith((" ", "-"))]
        new = [line[1:] for line in hunk if line.startswith((" ", "+"))]
        try:
            start = lines.index(old[0]) if old else len(lines)
            if old:
                while start <= len(lines) - len(old) and lines[start : start + len(old)] != old:
                    start += 1
                if start > len(lines) - len(old):
                    raise ValueError
        except (ValueError, IndexError) as exc:
            raise ToolExecutionError(ExecutionFailure("patch_context_mismatch", "patch does not match the current file", "apply_patch")) from exc
        lines[start : start + len(old)] = new
    return "".join(lines)


# Names used by callers that describe the same boundary more explicitly.
CopilotHostTools = HostToolExecutor
SandboxPolicy = HostToolPolicy
