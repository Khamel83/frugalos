import unittest

from hermes.backends import UHPBackend
from hermes.local_execution import FrugalOSResult


class FakeUHPClient:
    def __init__(self, submission=None, terminal=None):
        self.submission = submission or {"response_id": "resp-1", "status": "accepted"}
        self.terminal = terminal or {"status": "completed", "output_text": "finished"}
        self.created_metadata = None
        self.submitted = None
        self.waited = None
        self.cancelled = None

    def create_session(self, metadata):
        self.created_metadata = metadata
        return {"session_id": "session-1", "status": "created"}

    def submit_task(self, session_id, prompt, metadata):
        self.submitted = (session_id, prompt, metadata)
        return self.submission

    def wait_for_terminal(self, session_id, response_id):
        self.waited = (session_id, response_id)
        return self.terminal

    def cancel_task(self, session_id, response_id):
        self.cancelled = (session_id, response_id)
        return {"status": "cancelled"}


class UHPBackendTests(unittest.TestCase):
    def test_success_submits_prompt_metadata_and_preserves_session(self):
        client = FakeUHPClient()
        backend = UHPBackend(client, harness_id="hermes")

        result = backend.execute(
            "summarize the receipt",
            {
                "job_id": 42,
                "context": "samples/receipt.txt",
                "schema": "schemas/invoice.json",
                "budget_cents": 0,
                "project": "demo",
                "models": {"text": "llama"},
            },
        )

        self.assertTrue(result.success)
        self.assertEqual(result.result_data, "finished")
        self.assertEqual(result.backend_used, "uhp")
        self.assertEqual(result.session_id, "session-1")
        self.assertEqual(result.response_id, "resp-1")
        self.assertEqual(client.submitted[0], "session-1")
        self.assertEqual(client.submitted[1], "summarize the receipt")
        self.assertEqual(client.submitted[2]["context"], "samples/receipt.txt")
    def test_rejected_submission_is_a_failure_and_not_waited(self):
        client = FakeUHPClient(
            submission={
                "response_id": "resp-rejected",
                "status": "rejected",
                "error": "not allowed",
            }
        )
        result = UHPBackend(client).execute("blocked task", {"job_id": 7})

        self.assertFalse(result.success)
        self.assertIn("not allowed", result.error_message)
        self.assertEqual(result.session_id, "session-1")
        self.assertEqual(result.response_id, "resp-rejected")
        self.assertIsNone(client.waited)


    def test_success_exposes_backend_metadata_and_frugalos_result_shape(self):
        client = FakeUHPClient()
        backend = UHPBackend(client, harness_id="hermes")

        result = backend.execute(
            "summarize the receipt",
            {
                "job_id": 42,
                "project": "demo",
                "budget_cents": 0,
                "models": {"text": "llama"},
            },
        )

        self.assertIsInstance(result, FrugalOSResult)
        self.assertTrue(result.success)
        self.assertEqual(result["session_id"], "session-1")
        self.assertEqual(result.get("backend_used"), "uhp")
        self.assertEqual(result.get("result_data"), "finished")
        metadata = result.backend_metadata
        self.assertEqual(metadata["backend"], "uhp")
        self.assertEqual(metadata["session_id"], "session-1")
        self.assertEqual(metadata["response_id"], "resp-1")
        self.assertEqual(metadata["task_metadata"]["project"], "demo")
        self.assertEqual(metadata["task_metadata"]["harness_id"], "hermes")
        self.assertEqual(metadata["task_metadata"]["models"], {"text": "llama"})
    def test_failure_keeps_result_contract_shape(self):
        client = FakeUHPClient(
            submission={
                "response_id": "resp-rejected",
                "status": "rejected",
                "error": "denied",
            }
        )
        result = UHPBackend(client).execute("nope", {"job_id": 77})

        self.assertIsInstance(result, FrugalOSResult)
        self.assertFalse(result.success)
        self.assertEqual(result["success"], False)
        self.assertEqual(result.job_id, "77")
        self.assertIn("denied", result.error_message)
    def test_terminal_failure_is_a_failure(self):
        client = FakeUHPClient(
            terminal={"type": "response.failed", "error": {"message": "runner crashed"}}
        )
        result = UHPBackend(client).execute("run task", {"job_id": 8})

        self.assertFalse(result.success)
        self.assertIn("runner crashed", result.error_message)
        self.assertEqual(result.backend_used, "uhp")
        self.assertEqual(result.session_id, "session-1")
        self.assertEqual(result.response_id, "resp-1")
    def test_run_idea_matches_local_engine_contract_and_can_cancel(self):
        client = FakeUHPClient()
        backend = UHPBackend(client)

        result = backend.run_idea(
            "extract total",
            9,
            context="receipt.txt",
            schema="invoice.json",
            budget_cents=4,
            project="demo",
            models={"text": "llama"},
            trace_id="trace-9",
        )

        self.assertTrue(result.success)
        self.assertEqual(client.submitted[2]["job_id"], 9)
        self.assertEqual(client.submitted[2]["context"], "receipt.txt")
        self.assertEqual(client.submitted[2]["schema"], "invoice.json")
        self.assertEqual(client.submitted[2]["budget_cents"], 4)
        self.assertEqual(client.submitted[2]["project"], "demo")
        self.assertEqual(client.submitted[2]["models"], {"text": "llama"})
        self.assertEqual(client.submitted[2]["trace_id"], "trace-9")

        self.assertEqual(backend.cancel(), {"status": "cancelled"})
        self.assertEqual(client.cancelled, ("session-1", "resp-1"))


if __name__ == "__main__":
    unittest.main()
