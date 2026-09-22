import json
from pathlib import Path

from frugalos.host_tools import HostToolExecutor, HostToolPolicy, WorkspacePolicy


def make_executor(tmp_path: Path, *, tools=None, job_tools=None, allow_mutations=True):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    policy = HostToolPolicy(
        workspace=WorkspacePolicy(workspace, allow_mutations=allow_mutations),
        allowed_tools=frozenset(tools or {"read_file", "edit_file", "apply_patch"}),
    )
    return workspace, HostToolExecutor(policy, job_allowed_tools=job_tools)


def test_allowed_read_and_edit_stay_inside_workspace(tmp_path):
    workspace, tools = make_executor(tmp_path)
    (workspace / "note.txt").write_text("before")

    assert tools.read_file("note.txt") == "before"
    tools.edit_file("note.txt", "after")
    assert (workspace / "note.txt").read_text() == "after"


def test_rejected_paths_do_not_mutate_filesystem(tmp_path):
    workspace, tools = make_executor(tmp_path, tools={"edit_file"})
    outside = tmp_path / "outside.txt"
    outside.write_text("safe")
    escaped = workspace / "escaped"
    escaped.symlink_to(outside)

    traversal = tools.execute("edit_file", path="../outside.txt", content="bad")
    symlink = tools.execute("edit_file", path="escaped", content="bad")
    absolute = tools.execute("edit_file", path=str(outside), content="bad")

    assert not absolute.ok and absolute.failure.code == "path_outside_workspace"

    assert not traversal.ok and traversal.failure.code == "path_traversal"
    assert not symlink.ok and symlink.failure.code == "symlink_escape"
    assert outside.read_text() == "safe"
    assert not (workspace / "new.txt").exists()


def test_unlisted_tool_is_structured_failure_and_shell_is_not_exposed(tmp_path):
    _, tools = make_executor(tmp_path, tools={"read_file"}, job_tools={"read_file"})

    result = tools.execute("edit_file", path="file.txt", content="nope")
    shell = tools.execute("shell", command="touch forbidden")

    assert not result.ok
    assert result.failure.code == "tool_not_allowed"
    assert result.failure.tool == "edit_file"
    assert not shell.ok
    assert shell.failure.code == "tool_not_allowed"


def test_patch_authorizes_every_path_before_mutating(tmp_path):
    workspace, tools = make_executor(tmp_path, tools={"apply_patch"})
    (workspace / "allowed.txt").write_text("one\n")
    outside = tmp_path / "outside.txt"
    outside.write_text("safe\n")

    patch = """*** Begin Patch
*** Update File: allowed.txt
@@
-one
+changed
*** Update File: ../outside.txt
@@
-safe
+bad
*** End Patch
"""
    result = tools.execute("apply_patch", patch=patch)

    assert not result.ok
    assert result.failure.code == "path_traversal"
    assert (workspace / "allowed.txt").read_text() == "one\n"
    assert outside.read_text() == "safe\n"


def test_audit_metadata_contains_plain_decisions(tmp_path):
    workspace, tools = make_executor(tmp_path, tools={"read_file"})
    (workspace / "note.txt").write_text("text")
    tools.execute("read_file", path="note.txt")
    tools.execute("read_file", path="../blocked.txt")

    metadata = tools.audit_metadata()
    assert metadata["workspace"] == str(workspace.resolve())
    assert metadata["tool_decisions"][0]["allowed"] is True
    assert metadata["tool_decisions"][1]["reason"] == "path_traversal"
    assert all(isinstance(item, dict) for item in metadata["tool_decisions"])


def test_mutation_policy_denies_before_write(tmp_path):
    workspace, tools = make_executor(tmp_path, tools={"edit_file"}, allow_mutations=False)

    result = tools.execute("edit_file", path="note.txt", content="blocked")

    assert not result.ok
    assert result.failure.code == "mutation_denied"
    assert not (workspace / "note.txt").exists()


def test_runner_configures_copilot_policy_and_receipt_metadata(tmp_path):
    from frugalos.runner import _configure_host_tools, _write_receipt

    policy = {
        "copilot": {
            "enabled": True,
            "host_tools": {
                "allowed_tools": ["read_file"],
                "allow_mutations": False,
            },
            "workspace": {"allowed_paths": ["notes.txt"]},
        }
    }
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    (workspace / "notes.txt").write_text("safe")

    tools = _configure_host_tools(
        policy,
        host_tools=None,
        workspace=workspace,
        job_allowed_tools=["read_file"],
    )
    result = tools.execute("read_file", path="notes.txt")

    assert result.ok and result.value == "safe"
    assert result.decision.path == str(workspace / "notes.txt")

    class ReceiptsStub:
        def last(self):
            return {"job_id": "job"}

    receipt_path = tmp_path / "receipt.json"
    metadata = _write_receipt(ReceiptsStub(), receipt_path, tools)
    receipt = json.loads(receipt_path.read_text())

    assert metadata["tool_decisions"][0]["operation"] == "read_file"
    assert receipt["host_tools"] == metadata
