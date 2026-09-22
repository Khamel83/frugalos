import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import yaml

from frugalos.remote.copilot import CopilotExecutor
from frugalos.runner import run_job, select_backend


class FakeClient:
    def __init__(self):
        self.calls = []

    def complete(self, prompt, *, model, temperature):
        self.calls.append((prompt, model, temperature))
        return "fake copilot response"


class FakeExecutor:
    def __init__(self):
        self.calls = []

    def execute(self, prompt, model_cfg):
        self.calls.append((prompt, model_cfg))
        return "copilot output"


class FakeTemplateManager:
    def load_context_from_path(self, context_path):
        return "context"

    def build_prompt(self, **kwargs):
        return "prompt", "1.0"


class FakeReceipts:
    def __init__(self, project):
        self.project = project
        self.saved = []

    def save(self, **kwargs):
        self.saved.append(kwargs)

    def last(self):
        return {"project": self.project}

    def save_successful_example(self, **kwargs):
        pass


def policy_yaml(*, copilot_enabled):
    return yaml.safe_dump(
        {
            "models": {
                "T1_text": {"provider": "ollama", "name": "local"},
                "T2_copilot": {
                    "provider": "copilot",
                    "name": "github-copilot",
                    "enabled": copilot_enabled,
                },
            },
            "routing": {
                "k_samples": 3,
                "consensus_threshold": 0.67,
                "copilot": {"enabled": copilot_enabled, "agentic_jobs": True},
            },
        }
    )


class CopilotTests(unittest.TestCase):
    def test_executor_accepts_fake_sdk_client(self):
        client = FakeClient()
        executor = CopilotExecutor(client=client)

        result = executor.execute(
            "hello", {"name": "fake-model", "temp": 0.1}
        )

        self.assertEqual(result, "fake copilot response")
        self.assertEqual(client.calls, [("hello", "fake-model", 0.1)])

    def test_routing_requires_policy_and_explicit_opt_in(self):
        enabled_policy = yaml.safe_load(policy_yaml(copilot_enabled=True))
        disabled_policy = yaml.safe_load(policy_yaml(copilot_enabled=False))

        self.assertEqual(
            select_backend(enabled_policy, 10, remote_allowed=True), "local"
        )
        self.assertEqual(
            select_backend(enabled_policy, 10, backend="copilot", remote_allowed=True),
            "copilot",
        )
        self.assertEqual(
            select_backend(enabled_policy, 10, agentic_job=True, remote_allowed=True),
            "copilot",
        )
        self.assertEqual(
            select_backend(disabled_policy, 10, backend="copilot", remote_allowed=True),
            "local",
        )
        self.assertEqual(
            select_backend(
                enabled_policy,
                10,
                backend="local",
                agentic_job=True,
                remote_allowed=True,
            ),
            "local",
        )

    def test_both_policy_switches_are_required(self):
        model_disabled = yaml.safe_load(policy_yaml(copilot_enabled=True))
        model_disabled["models"]["T2_copilot"]["enabled"] = False
        self.assertEqual(
            select_backend(model_disabled, 10, backend="copilot", remote_allowed=True),
            "local",
        )

        routing_disabled = yaml.safe_load(policy_yaml(copilot_enabled=True))
        routing_disabled["routing"]["copilot"]["enabled"] = False
        self.assertEqual(
            select_backend(routing_disabled, 10, backend="copilot", remote_allowed=True),
            "local",
        )

    def test_budget_and_remote_consent_block_copilot_before_execution(self):
        policy = yaml.safe_load(policy_yaml(copilot_enabled=True))
        executor = FakeExecutor()

        with patch.dict(os.environ, {"FRUGAL_ALLOW_REMOTE": "1"}):
            self.assertEqual(
                select_backend(policy, 0, backend="copilot"), "local"
            )
        with patch.dict(os.environ, {"FRUGAL_ALLOW_REMOTE": "0"}):
            self.assertEqual(
                select_backend(policy, 10, backend="copilot"), "local"
            )
        self.assertEqual(executor.calls, [])

    def test_default_run_stays_on_local_path(self):
        policy = policy_yaml(copilot_enabled=True)
        executor = FakeExecutor()
        with tempfile.TemporaryDirectory() as tmp:
            outdir = Path(tmp)
            with patch("frugalos.runner.create_template_manager_from_config", return_value=FakeTemplateManager()), \
                 patch("frugalos.runner.k_sample", return_value=["local output"] * 3), \
                 patch("frugalos.runner.Receipts", FakeReceipts):
                result = run_job(
                    goal="goal",
                    project="test",
                    context_path=None,
                    schema_path=None,
                    budget_cents=10,
                    outdir=outdir,
                    policy_yaml=policy,
                    copilot_executor=executor,
                )

        self.assertEqual(result["summary"], "local success")
        self.assertEqual(executor.calls, [])

    def test_blocked_run_never_starts_copilot_client(self):
        policy = policy_yaml(copilot_enabled=True)
        factory_calls = []

        def make_client():
            factory_calls.append(True)
            return FakeClient()

        executor = CopilotExecutor(client_factory=make_client)
        with tempfile.TemporaryDirectory() as tmp:
            outdir = Path(tmp)
            with patch.dict(os.environ, {"FRUGAL_ALLOW_REMOTE": "1"}), \
                 patch("frugalos.runner.create_template_manager_from_config", return_value=FakeTemplateManager()), \
                 patch("frugalos.runner.k_sample", return_value=["local output"] * 3), \
                 patch("frugalos.runner.Receipts", FakeReceipts):
                result = run_job(
                    goal="goal",
                    project="test",
                    context_path=None,
                    schema_path=None,
                    budget_cents=0,
                    outdir=outdir,
                    policy_yaml=policy,
                    backend="copilot",
                    copilot_executor=executor,
                )

        self.assertEqual(result["summary"], "local success")
        self.assertEqual(factory_calls, [])

    def test_allowed_copilot_job_uses_injected_executor(self):
        policy = policy_yaml(copilot_enabled=True)
        executor = FakeExecutor()
        with tempfile.TemporaryDirectory() as tmp:
            outdir = Path(tmp)
            with patch.dict(os.environ, {"FRUGAL_ALLOW_REMOTE": "1"}), \
                 patch("frugalos.runner.create_template_manager_from_config", return_value=FakeTemplateManager()), \
                 patch("frugalos.runner.Receipts", FakeReceipts):
                result = run_job(
                    goal="goal",
                    project="test",
                    context_path=None,
                    schema_path=None,
                    budget_cents=10,
                    outdir=outdir,
                    policy_yaml=policy,
                    backend="copilot",
                    copilot_executor=executor,
                )
            self.assertEqual(result["summary"], "copilot success")
            self.assertEqual(len(executor.calls), 1)
            self.assertEqual((outdir / "result.txt").read_text(), "copilot output")



if __name__ == "__main__":
    unittest.main()
