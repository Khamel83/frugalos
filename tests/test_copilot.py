from __future__ import annotations

import json
import os
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from typer.testing import CliRunner

from frugalos.cli import app


from frugalos.copilot import (
    CopilotAction,
    CopilotError,
    CopilotRequest,
    CopilotPolicyError,
    run_copilot_job,
    validate_copilot_settings,
)


from contextlib import contextmanager

@contextmanager
def working_directory(path: Path):
    old = Path.cwd()
    os.chdir(path)
    try:
        yield
    finally:
        os.chdir(old)


class FakeCopilot:
    def __init__(self, out_of_scope: bool = False):
        self.out_of_scope = out_of_scope
        self.completed = False
        self.cancelled = False

    def plan(self, request: CopilotRequest):
        actions = [CopilotAction("edit", "allowed.txt", "edited by copilot")]
        if self.out_of_scope:
            actions.append(CopilotAction("edit", "outside.txt", "must not be written"))
        return actions

    def complete(self, request: CopilotRequest, actions: list[CopilotAction]):
        self.completed = True
        return {"status": "done", "changed": [action.path for action in actions]}

    def cancel(self):
        self.cancelled = True


class CopilotEndToEndTest(unittest.TestCase):
    def test_allowed_edit_schema_validation_receipt_and_blocked_edit(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            workspace = root / "workspace"
            workspace.mkdir()
            (workspace / "allowed.txt").write_text("before")
            context = root / "context.txt"
            context.write_text("repository task")
            schema = root / "result-schema.json"
            schema.write_text(
                json.dumps(
                    {
                        "type": "object",
                        "required": ["status", "changed"],
                        "properties": {
                            "status": {"const": "done"},
                            "changed": {"type": "array", "items": {"type": "string"}},
                        },
                        "additionalProperties": False,
                    }
                )
            )
            policy = """
privacy:
  min_level: P1
  allow_full_context: true
agentic:
  copilot:
    enabled: true
    allow_remote: true
    min_budget_cents: 1
    privacy_level: P1
    allowed_tools: [edit]
    allowed_files: []
"""

            with patch.dict(
                os.environ,
                {"FRUGAL_ALLOW_REMOTE": "1", "FRUGAL_ALLOW_COPILOT": "0"},
                clear=False,
            ), working_directory(root):
                outdir = root / "out" / "demo" / "allowed"
                outdir.mkdir(parents=True)
                good_client = FakeCopilot()
                result = run_copilot_job(
                    goal="edit the repository file",
                    project="demo",
                    context_path=str(context),
                    schema_path=str(schema),
                    budget_cents=5,
                    outdir=outdir,
                    policy_yaml=policy,
                    workspace=workspace,
                    tools=["edit"],
                    allow_files=["allowed.txt"],
                    client=good_client,
                )

                self.assertEqual(result["summary"], "copilot success")
                self.assertEqual((workspace / "allowed.txt").read_text(), "edited by copilot")
                self.assertFalse((workspace / "outside.txt").exists())
                self.assertTrue(good_client.completed)
                receipt = json.loads((outdir / "receipt.json").read_text())
                self.assertEqual(receipt["why"], "ok_copilot")
                self.assertEqual(receipt["consensus_votes"], "validated_schema")
                self.assertEqual(json.loads((outdir / "result.txt").read_text())["status"], "done")

                blocked_outdir = root / "out" / "demo" / "blocked"
                blocked_outdir.mkdir(parents=True)
                blocked_client = FakeCopilot(out_of_scope=True)
                with self.assertRaises(CopilotError) as error:
                    run_copilot_job(
                        goal="edit the repository file",
                        project="demo",
                        context_path=str(context),
                        schema_path=str(schema),
                        budget_cents=5,
                        outdir=blocked_outdir,
                        policy_yaml=policy,
                        workspace=workspace,
                        tools=["edit"],
                        allow_files=["allowed.txt"],
                        client=blocked_client,
                    )
                self.assertIn("not allowlisted", str(error.exception))
                self.assertFalse((workspace / "outside.txt").exists())
                self.assertFalse(blocked_client.completed)
                self.assertTrue(blocked_client.cancelled)
                with sqlite3.connect(root / "out" / "receipts.sqlite") as connection:
                    why = connection.execute(
                        "SELECT why FROM receipts WHERE job_id=?", ("blocked",)
                    ).fetchone()[0]
                self.assertTrue(why.startswith("copilot_failed:"))

    def test_cli_requires_explicit_copilot_opt_in(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            workspace = root / "workspace"
            workspace.mkdir()
            (workspace / "allowed.txt").write_text("before")
            with patch.dict(
                os.environ,
                {"FRUGAL_ALLOW_REMOTE": "1", "FRUGAL_ALLOW_COPILOT": "0"},
                clear=False,
            ), working_directory(root):
                result = CliRunner().invoke(
                    app,
                    [
                        "run",
                        "--goal",
                        "edit the repository file",
                        "--executor",
                        "copilot",
                        "--budget-cents",
                        "5",
                        "--workspace",
                        str(workspace),
                        "--tool",
                        "edit",
                        "--allow-file",
                        "allowed.txt",
                    ],
                )

            self.assertNotEqual(result.exit_code, 0)
            self.assertIn("Copilot rejected", result.stdout)
            self.assertNotIn("Result:", result.stdout)

    def test_remote_budget_and_privacy_gates_reject_before_execution(self):
        base = {
            "privacy": {"min_level": "P1", "allow_full_context": True},
            "agentic": {
                "copilot": {
                    "enabled": True,
                    "allow_remote": True,
                    "min_budget_cents": 1,
                    "privacy_level": "P1",
                    "allowed_tools": ["edit"],
                }
            },
        }
        with tempfile.TemporaryDirectory() as temp:
            workspace = Path(temp)
            with patch.dict(os.environ, {"FRUGAL_ALLOW_REMOTE": "0"}, clear=False):
                with self.assertRaisesRegex(CopilotPolicyError, "remote execution"):
                    validate_copilot_settings(
                        base,
                        budget_cents=5,
                        workspace=workspace,
                        tools=["edit"],
                        allow_files=["allowed.txt"],
                    )
            with patch.dict(os.environ, {"FRUGAL_ALLOW_REMOTE": "1"}, clear=False):
                with self.assertRaisesRegex(CopilotPolicyError, "at least 1"):
                    validate_copilot_settings(
                        base,
                        budget_cents=0,
                        workspace=workspace,
                        tools=["edit"],
                        allow_files=["allowed.txt"],
                    )
                private = {**base, "privacy": {"min_level": "P0", "allow_full_context": False}}
                with self.assertRaisesRegex(CopilotPolicyError, "privacy policy"):
                    validate_copilot_settings(
                        private,
                        budget_cents=5,
                        workspace=workspace,
                        tools=["edit"],
                        allow_files=["allowed.txt"],
                    )


if __name__ == "__main__":
    unittest.main()
