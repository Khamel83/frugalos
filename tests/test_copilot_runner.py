from __future__ import annotations

import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from frugalos.runner import run_job
import frugalos.ledger as ledger


POLICY = """
models:
  Copilot:
    provider: copilot
    name: github/model
    input_cents_per_1k_tokens: 1
    output_cents_per_1k_tokens: 1
routing:
  backend: copilot
  k_samples: 3
  consensus_threshold: 0.67
  max_retries_copilot: 1
privacy:
  remote_allowed: true
prompts:
  template_cache_ttl_seconds: 0
"""

SCHEMA = {"type": "object", "required": ["answer"], "properties": {"answer": {"type": "string"}}}


class CopilotRunnerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.db = self.root / "receipts.sqlite"
        self.old_db = ledger.DB
        ledger.DB = self.db

    def tearDown(self):
        ledger.DB = self.old_db
        self.tmp.cleanup()

    def run_copilot(self, client, budget=20, policy=POLICY, schema=None, privacy=None):
        outdir = self.root / "job"
        outdir.mkdir()
        schema_path = None
        if schema is not None:
            schema_path = self.root / "schema.json"
            schema_path.write_text(json.dumps(schema))
        return run_job(
            goal="answer",
            project="test",
            context_path=None,
            schema_path=str(schema_path) if schema_path else None,
            budget_cents=budget,
            outdir=outdir,
            policy_yaml=policy,
            privacy_level=privacy,
            copilot_client=client,
        )

    def rows(self):
        con = sqlite3.connect(self.db)
        return con.execute("SELECT cost_cents, tier, validation_outcome, session_id, tool_edit_outcome FROM receipts").fetchall()

    def test_matching_samples_use_configured_consensus_and_receipts(self):
        calls = []

        def client(**kwargs):
            calls.append(kwargs)
            return {"text": '{"answer":"ok"}', "model": "github/model", "session_id": "s1",
                    "usage": {"input_tokens": 100, "output_tokens": 100}, "cost_cents": 1,
                    "tool_edit_outcome": "none"}

        result = self.run_copilot(client, budget=3, schema=SCHEMA)
        self.assertEqual(result["summary"], "copilot success")
        self.assertEqual(len(calls), 3)
        self.assertEqual(json.loads((self.root / "job" / "result.txt").read_text()), {"answer": "ok"})
        rows = self.rows()
        self.assertEqual(len(rows), 3)
        self.assertTrue(all(row[1] == "Copilot" and row[2] == "success" for row in rows))
        self.assertTrue(all(row[3] == "s1" and row[4] == "none" for row in rows))

    def test_schema_invalid_result_is_failed_after_retry(self):
        calls = []

        def client(**kwargs):
            calls.append(kwargs)
            return {"text": '{"wrong":"value"}', "usage": {"input_tokens": 1, "output_tokens": 1}, "cost_cents": 1}

        result = self.run_copilot(client, budget=20, schema=SCHEMA)
        self.assertEqual(result["summary"], "copilot failed")
        self.assertEqual(len(calls), 6)
        self.assertIn("schema_invalid", result["errors"])
        self.assertNotEqual(result["summary"], "copilot success")

    def test_budget_stops_samples_and_retry(self):
        calls = []

        def client(**kwargs):
            calls.append(kwargs)
            return {"text": '{"answer":"ok"}', "usage": {"input_tokens": 1, "output_tokens": 1}, "cost_cents": 1}

        result = self.run_copilot(client, budget=1, schema=SCHEMA)
        self.assertEqual(result["summary"], "copilot failed")
        self.assertEqual(len(calls), 1)
        self.assertIn("budget_exhausted", result["errors"])

    def test_p2_blocks_before_client_and_context_transmission(self):
        calls = []

        def client(**kwargs):
            calls.append(kwargs)
            return {"text": "should not run", "cost_cents": 1}

        private = self.root / "private.txt"
        private.write_text("private context")
        policy = POLICY.replace("remote_allowed: true", "remote_allowed: true")
        result = run_job(
            goal="answer", project="test", context_path=str(private), schema_path=None,
            budget_cents=20, outdir=self.root / "job", policy_yaml=policy,
            privacy_level="P2", copilot_client=client,
        )
        self.assertEqual(result["summary"], "copilot blocked")
        self.assertEqual(calls, [])
        self.assertEqual(self.rows()[0][0], None)

    def test_policy_rates_price_response_without_sdk_cost(self):
        def client(**kwargs):
            return {"text": '{"answer":"ok"}', "usage": {"input_tokens": 1000, "output_tokens": 1000}}

        result = self.run_copilot(client, budget=6, schema=SCHEMA)
        self.assertEqual(result["summary"], "copilot success")
        self.assertEqual([row[0] for row in self.rows()], [2, 2, 2])


    def test_policy_rates_without_usage_do_not_create_zero_cost(self):
        def client(**kwargs):
            return {"text": '{"answer":"ok"}'}

        result = self.run_copilot(client, budget=20, schema=SCHEMA)
        self.assertEqual(result["summary"], "copilot failed")
        self.assertIsNone(self.rows()[0][0])
        self.assertIn("cost_unavailable", result["errors"])

    def test_explicit_non_copilot_backend_keeps_local_pipeline(self):
        policy = POLICY.replace(
            "models:\n",
            "models:\n  T1_text: {provider: ollama, name: local-model, temp: 0.2}\n",
        ).replace("backend: copilot", "backend: ollama")
        outdir = self.root / "local-job"
        with patch("frugalos.runner.generate_once", return_value='{"answer":"local"}') as generate:
            result = run_job(
                goal="answer", project="test", context_path=None, schema_path=None,
                budget_cents=0, outdir=outdir, policy_yaml=policy, backend="ollama",
            )
        self.assertEqual(result["summary"], "local success")
        self.assertEqual(generate.call_count, 3)
    def test_missing_cost_is_not_recorded_as_zero(self):
        def client(**kwargs):
            return {"text": '{"answer":"ok"}', "usage": {"input_tokens": 1, "output_tokens": 1}}

        policy = POLICY.replace("input_cents_per_1k_tokens", "unknown_input_rate").replace(
            "output_cents_per_1k_tokens", "unknown_output_rate"
        )
        result = self.run_copilot(client, budget=20, schema=SCHEMA, policy=policy)
        self.assertEqual(result["summary"], "copilot failed")
        self.assertEqual(self.rows()[0][0], None)
        self.assertIn("cost_unavailable", self.rows()[0][2])
        self.assertIn("cost_unavailable", result["errors"])

    def test_existing_ollama_path_still_uses_local_pipeline(self):
        policy = """
models:
  T1_text: {provider: ollama, name: local-model, temp: 0.2}
routing:
  k_samples: 3
  consensus_threshold: 0.67
privacy:
  remote_allowed: true
prompts:
  template_cache_ttl_seconds: 0
"""
        outdir = self.root / "local-job"
        with patch("frugalos.runner.generate_once", return_value='{"answer":"local"}') as generate:
            result = run_job(
                goal="answer", project="test", context_path=None, schema_path=None,
                budget_cents=0, outdir=outdir, policy_yaml=policy,
            )
        self.assertEqual(result["summary"], "local success")
        self.assertEqual(generate.call_count, 3)


if __name__ == "__main__":
    unittest.main()
