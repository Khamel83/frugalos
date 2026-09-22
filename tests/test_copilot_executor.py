import asyncio
import unittest

from frugalos.copilot import ExecutionStatus, CopilotExecutor


class FakeProcess:
    def __init__(self):
        self.running = True
        self.terminated = False
        self.killed = False

    def poll(self):
        return None if self.running else 0

    def terminate(self):
        self.terminated = True
        self.running = False

    def kill(self):
        self.killed = True
        self.running = False

    def wait(self, timeout=None):
        self.running = False


class FakeSession:
    def __init__(self, session_id, behavior):
        self.session_id = session_id
        self.behavior = behavior
        self.cancelled = False
        self.closed = False

    async def run(self, prompt):
        return await self.behavior(self, prompt)

    async def cancel(self):
        self.cancelled = True

    async def close(self):
        self.closed = True


class FakeClient:
    def __init__(self, behavior, *, resumable=True):
        self.behavior = behavior
        self.resumable = resumable
        self.process = FakeProcess()
        self.sessions = []
        self.closed = False
        self.cancelled = False
        self.started = False

    async def start(self):
        self.started = True

    async def create_session(self):
        session = FakeSession("session-1", self.behavior)
        self.sessions.append(session)
        return session

    async def resume_session(self, session_id):
        if not self.resumable:
            raise AssertionError("resume should not be called when unsupported")
        session = FakeSession(session_id, self.behavior)
        self.sessions.append(session)
        return session

    async def close(self):
        self.closed = True

    async def cancel(self):
        self.cancelled = True


class AuthenticationError(Exception):
    pass


class ToolRejectedError(Exception):
    pass


class CopilotLifecycleTests(unittest.IsolatedAsyncioTestCase):
    async def test_success_closes_session_and_child_process(self):
        async def behavior(session, prompt):
            return "answer"

        client = FakeClient(behavior)
        result = await CopilotExecutor(sdk=client).execute("question")

        self.assertEqual(result.status, ExecutionStatus.SUCCESS)
        self.assertEqual(result.output, "answer")
        self.assertTrue(client.sessions[0].closed)
        self.assertTrue(client.closed)
        self.assertTrue(client.process.terminated)

    async def test_authentication_failure_is_typed_and_not_quality_failure(self):
        async def behavior(session, prompt):
            raise AuthenticationError("token rejected")

        client = FakeClient(behavior)
        result = await CopilotExecutor(sdk=client).execute("question")

        self.assertEqual(result.status, ExecutionStatus.AUTHENTICATION_FAILED)
        self.assertEqual(type(result.error).__name__, "CopilotAuthenticationError")
        self.assertNotEqual(result.status, ExecutionStatus.MALFORMED_OUTPUT)
        self.assertTrue(client.closed)


    async def test_entitlement_failure_is_typed(self):
        async def behavior(session, prompt):
            raise RuntimeError("subscription entitlement required")

        client = FakeClient(behavior)
        result = await CopilotExecutor(sdk=client).execute("question")

        self.assertEqual(result.status, ExecutionStatus.ENTITLEMENT_FAILED)
        self.assertEqual(type(result.error).__name__, "CopilotEntitlementError")
        self.assertTrue(client.closed)

    async def test_timeout_cancels_sdk_and_process(self):
        started = asyncio.Event()

        async def behavior(session, prompt):
            started.set()
            await asyncio.Event().wait()

        client = FakeClient(behavior)
        task = asyncio.create_task(CopilotExecutor(sdk=client, timeout=0.02).execute("question"))
        await started.wait()
        result = await task

        self.assertEqual(result.status, ExecutionStatus.TIMEOUT)
        self.assertTrue(client.sessions[0].cancelled)
        self.assertTrue(client.process.terminated)

    async def test_runner_cancellation_reaches_sdk_and_cleanup(self):
        started = asyncio.Event()

        async def behavior(session, prompt):
            started.set()
            await asyncio.Event().wait()

        client = FakeClient(behavior)
        task = asyncio.create_task(CopilotExecutor(sdk=client, timeout=10).execute("question"))
        await started.wait()
        task.cancel()

        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertTrue(client.sessions[0].cancelled)
        self.assertTrue(client.closed)
        self.assertFalse(client.process.running)

    async def test_cancellation_event_returns_distinct_result(self):
        started = asyncio.Event()
        cancellation = asyncio.Event()

        async def behavior(session, prompt):
            started.set()
            await asyncio.Event().wait()

        client = FakeClient(behavior)
        task = asyncio.create_task(
            CopilotExecutor(sdk=client, timeout=10).execute(
                "question", cancellation_event=cancellation
            )
        )
        await started.wait()
        cancellation.set()
        result = await task

        self.assertEqual(result.status, ExecutionStatus.CANCELLED)
        self.assertTrue(client.sessions[0].cancelled)

    async def test_preexisting_cancellation_reaches_client(self):
        cancellation = asyncio.Event()
        cancellation.set()
        client = FakeClient(lambda session, prompt: asyncio.sleep(0))

        result = await CopilotExecutor(sdk=client).execute(
            "question", cancellation_event=cancellation
        )

        self.assertEqual(result.status, ExecutionStatus.CANCELLED)
        self.assertTrue(client.cancelled)
        self.assertTrue(client.closed)

    async def test_not_implemented_resume_is_explicit(self):
        async def behavior(session, prompt):
            return "unused"

        client = FakeClient(behavior)

        async def unsupported(session_id):
            raise NotImplementedError("resume unavailable")

        client.resume_session = unsupported
        result = await CopilotExecutor(sdk=client).execute(
            "question", session_id="session-42"
        )

        self.assertEqual(result.status, ExecutionStatus.RESUME_UNSUPPORTED)
        self.assertEqual(result.session_id, "session-42")
        self.assertIn("resume", str(result.error).lower())
        self.assertTrue(client.closed)


    async def test_interruption_resumes_recorded_session(self):
        calls = 0

        async def behavior(session, prompt):
            nonlocal calls
            calls += 1
            if calls == 1:
                raise ConnectionError("SDK disconnected")
            return "resumed answer"

        client = FakeClient(behavior)
        result = await CopilotExecutor(sdk=client).execute("question")

        self.assertEqual(result.status, ExecutionStatus.SUCCESS)
        self.assertTrue(result.resumed)
        self.assertEqual(result.session_id, "session-1")
        self.assertEqual(len(client.sessions), 2)
        self.assertTrue(client.sessions[0].closed)
        self.assertTrue(client.sessions[1].closed)

    async def test_interruption_without_resume_is_explicit(self):
        async def behavior(session, prompt):
            raise ConnectionError("SDK disconnected")

        client = FakeClient(behavior)
        client.resume_session = None
        result = await CopilotExecutor(sdk=client).execute("question")

        self.assertEqual(result.status, ExecutionStatus.RESUME_UNSUPPORTED)
        self.assertEqual(result.session_id, "session-1")
        self.assertIn("resume", str(result.error).lower())

    async def test_malformed_output_and_tool_rejection_still_cleanup(self):
        async def malformed(session, prompt):
            return None

        client = FakeClient(malformed)
        result = await CopilotExecutor(sdk=client).execute("question")
        self.assertEqual(result.status, ExecutionStatus.MALFORMED_OUTPUT)
        self.assertTrue(client.closed)
        self.assertFalse(client.process.running)

        async def rejected(session, prompt):
            raise ToolRejectedError("tool denied")

        rejected_client = FakeClient(rejected)
        result = await CopilotExecutor(sdk=rejected_client).execute("question")
        self.assertEqual(result.status, ExecutionStatus.TOOL_REJECTED)
        self.assertTrue(rejected_client.closed)
        self.assertFalse(rejected_client.process.running)


if __name__ == "__main__":
    unittest.main()
