import queue
import threading
import time
import unittest

from hermes.backends.uhp_backend import UHPBackend
from hermes.local_execution import LocalExecutionEngine


class BlockingStream:
    def __init__(self, *frames):
        self._frames = queue.Queue()
        for frame in frames:
            self._frames.put(frame)
        self.closed = 0

    def __iter__(self):
        return self

    def __next__(self):
        frame = self._frames.get()
        if frame is StopIteration:
            raise StopIteration
        return frame

    def close(self):
        self.closed += 1
        self._frames.put(StopIteration)

    def push(self, frame):
        self._frames.put(frame)


class FakeUHPClient:
    def __init__(self, stream=None, block_create=False):
        self.stream = stream or BlockingStream({"type": "completed", "result": "ok"})
        self.block_create = block_create
        self.create_started = threading.Event()
        self.release_create = threading.Event()
        self.cancelled = []
        self.closed_sessions = []
        self.submitted = []

    def create_session(self, metadata):
        self.create_started.set()
        if self.block_create:
            self.release_create.wait(timeout=2)
        return {"session_id": "session-1"}

    def submit_task(self, session_id, prompt, metadata):
        self.submitted.append((session_id, prompt, metadata))

    def stream_events(self, session_id):
        return self.stream

    def cancel_session(self, session_id):
        self.cancelled.append(session_id)

    def close_session(self, session_id):
        self.closed_sessions.append(session_id)

class BrokenStream:
    def __init__(self):
        self.closed = 0

    def __iter__(self):
        return self

    def __next__(self):
        raise ConnectionError("transport interrupted")

    def close(self):
        self.closed += 1



class UHPBackendCancellationTests(unittest.TestCase):
    def test_success_closes_stream_and_session(self):
        stream = BlockingStream(
            {"type": "output", "text": "hello"},
            {"type": "completed"},
        )
        client = FakeUHPClient(stream)
        result = UHPBackend(client).execute("prompt", "job-1")

        self.assertTrue(result.success)
        self.assertEqual(result.result_data, "hello")
        self.assertEqual(stream.closed, 1)
        self.assertEqual(client.closed_sessions, ["session-1"])

    def test_cancel_during_stream_is_idempotent_and_ignores_late_completion(self):
        stream = BlockingStream({"type": "output", "text": "partial"})
        client = FakeUHPClient(stream)
        backend = UHPBackend(client)
        result_holder = []

        thread = threading.Thread(
            target=lambda: result_holder.append(backend.execute("prompt", "job-2")),
            daemon=True,
        )
        thread.start()
        while backend.active_session("job-2") is None:
            time.sleep(0.001)

        self.assertTrue(backend.cancel("job-2"))
        self.assertTrue(backend.cancel("job-2"))
        stream.push({"type": "completed", "result": "late success"})
        thread.join(timeout=2)

        self.assertFalse(result_holder[0].success)
        self.assertTrue(result_holder[0].cancelled)
        self.assertEqual(client.cancelled, ["session-1"])
        self.assertEqual(stream.closed, 1)
        self.assertEqual(client.closed_sessions, ["session-1"])
        self.assertNotEqual(result_holder[0].result_data, "late success")

    def test_cancel_before_session_creation_is_safe(self):
        client = FakeUHPClient(block_create=True)
        backend = UHPBackend(client)
        result_holder = []
        thread = threading.Thread(
            target=lambda: result_holder.append(backend.execute("prompt", "job-3")),
            daemon=True,
        )
        thread.start()
        self.assertTrue(client.create_started.wait(timeout=2))
        self.assertTrue(backend.cancel("job-3"))
        client.release_create.set()
        thread.join(timeout=2)

        self.assertTrue(result_holder[0].cancelled)
        self.assertEqual(client.cancelled, ["session-1"])
        self.assertEqual(client.closed_sessions, ["session-1"])

    def test_failure_closes_stream_and_session(self):
        stream = BlockingStream({"type": "failure", "error": "rejected"})
        client = FakeUHPClient(stream)
        result = UHPBackend(client).execute("prompt", "job-failure")

        self.assertFalse(result.success)
        self.assertFalse(result.cancelled)
        self.assertIn("rejected", result.error_message)
        self.assertEqual(stream.closed, 1)
        self.assertEqual(client.closed_sessions, ["session-1"])

    def test_transport_interruption_closes_stream_and_session(self):
        stream = BrokenStream()
        client = FakeUHPClient(stream)
        result = UHPBackend(client).execute("prompt", "job-transport")

        self.assertFalse(result.success)
        self.assertIn("transport interrupted", result.error_message)
        self.assertEqual(stream.closed, 1)
        self.assertEqual(client.closed_sessions, ["session-1"])

    def test_cancel_after_terminal_completion_is_safe(self):
        client = FakeUHPClient()
        backend = UHPBackend(client)
        result = backend.execute("prompt", "job-4")

        self.assertTrue(result.success)
        self.assertFalse(backend.cancel("job-4"))
        self.assertEqual(client.cancelled, [])

    def test_local_execution_uses_existing_cancellation_contract(self):
        client = FakeUHPClient(BlockingStream())
        backend = UHPBackend(client)
        engine = LocalExecutionEngine(uhp_backend=backend)
        result_holder = []
        thread = threading.Thread(
            target=lambda: result_holder.append(engine.run_idea("prompt", 5)),
            daemon=True,
        )
        thread.start()
        while backend.active_session(5) is None:
            time.sleep(0.001)
        self.assertTrue(engine.cancel_job(5))
        thread.join(timeout=2)

        self.assertTrue(result_holder[0].cancelled)
        self.assertFalse(result_holder[0].success)
        self.assertEqual(client.cancelled, ["session-1"])


if __name__ == "__main__":
    unittest.main()
