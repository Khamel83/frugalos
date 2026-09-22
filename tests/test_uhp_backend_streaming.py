import unittest

from hermes.backends.uhp_backend import UHPBackend
from hermes.streaming.streaming_manager import StreamingManager, StreamEventType


class FakeStream:
    def __init__(self):
        self.events = []
        self.completed = []

    async def send_token(self, token, metadata=None):
        self.events.append(("token", token, metadata))

    async def send_metadata(self, metadata):
        self.events.append(("metadata", metadata))

    async def send_function_call(self, name, arguments):
        self.events.append(("function_call", name, arguments))

    async def send_function_result(self, result):
        self.events.append(("function_result", result))

    async def send_error(self, message, code=None):
        self.events.append(("error", message, code))

    async def complete(self, metadata=None):
        self.completed.append(metadata or {})


class FakeEvents:
    def __init__(self, events, error=None):
        self.events = events
        self.error = error
        self.closed = False

    def __aiter__(self):
        return self

    async def __anext__(self):
        if self.events:
            return self.events.pop(0)
        if self.error is not None:
            error, self.error = self.error, None
            raise error
        raise StopAsyncIteration

    async def aclose(self):
        self.closed = True

class UHPStreamingTests(unittest.IsolatedAsyncioTestCase):
    async def test_output_status_and_tool_events_are_incremental_and_ordered(self):
        callback_events = []
        stream = FakeStream()
        source = FakeEvents([
            ": keepalive\n\n",
            {"type": "session.keepalive"},
            {"type": "response.created", "response": {"status": "in_progress"}},
            {"type": "response.output_text.delta", "delta": "hello"},
            {"type": "tool", "name": "read_file", "arguments": {"path": "README.md"}},
            {"type": "response.output_text.delta", "delta": " world"},
            {"type": "response.completed", "response": {
                "id": "resp_1", "status": "completed", "metadata": {"session_id": "sess_1"}
            }},
        ])

        result = await UHPBackend().execute(
            "read README", event_source=source, stream=stream, callback=callback_events.append
        )

        self.assertTrue(result.success)
        self.assertEqual(result.session_id, "sess_1")
        self.assertEqual(
            [event["type"] for event in callback_events],
            ["metadata", "token", "function_call", "token", "completed"],
        )
        self.assertEqual([event[1] for event in stream.events if event[0] == "token"], ["hello", " world"])
        self.assertEqual(stream.events[2][0], "function_call")
        self.assertEqual(len(stream.completed), 1)

    async def test_completion_is_terminal_and_emitted_once(self):
        callback_events = []
        source = FakeEvents([
            {"type": "response.completed", "result": {"answer": 42}, "response_id": "resp_2"},
            {"type": "response.completed", "result": {"answer": "late"}},
        ])

        result = await UHPBackend().execute(
            "answer", event_source=source, callback=callback_events.append
        )

        self.assertTrue(result.success)
        self.assertEqual(result.result_data, {"answer": 42})
        self.assertEqual([event["type"] for event in callback_events], ["completed"])
        self.assertEqual(result.response_id, "resp_2")

    async def test_cancellation_uses_hermes_error_semantics(self):
        callback_events = []
        stream = FakeStream()
        source = FakeEvents([
            {"type": "response.output_text.delta", "delta": "partial"},
            {"type": "response.failed", "response": {
                "status": "cancelled", "error": {"message": "stopped by user"}
            }},
        ])

        result = await UHPBackend().execute(
            "cancel", event_source=source, stream=stream, callback=callback_events.append
        )

        self.assertFalse(result.success)
        self.assertTrue(result.cancelled)
        self.assertEqual(result.status, "cancelled")
        self.assertEqual(stream.events[-1], ("error", "stopped by user", "CANCELLED"))
        self.assertEqual(stream.completed, [])

    async def test_direct_cancellation_frame_uses_cancelled_semantics(self):
        callback_events = []
        source = FakeEvents([
            {
                "type": "response.cancelled",
                "response": {"status": "cancelled", "error": {"message": "stopped"}},
            },
        ])

        result = await UHPBackend().execute(
            "cancel", event_source=source, callback=callback_events.append
        )

        self.assertFalse(result.success)
        self.assertTrue(result.cancelled)
        self.assertEqual(result.error_message, "stopped")
        self.assertEqual(callback_events[0]["data"]["errorCode"], "CANCELLED")


    async def test_malformed_frame_fails_without_success(self):
        callback_events = []
        stream = FakeStream()
        source = FakeEvents([
            {"type": "response.output_text.delta", "delta": 123},
        ])

        result = await UHPBackend().execute(
            "bad", event_source=source, stream=stream, callback=callback_events.append
        )

        self.assertFalse(result.success)
        self.assertIn("missing string text payload", result.error_message)
        self.assertEqual([event["type"] for event in callback_events], ["error"])
        self.assertEqual(stream.completed, [])

    async def test_interrupted_stream_does_not_report_success(self):
        stream = FakeStream()
        source = FakeEvents([
            {"type": "response.output_text.delta", "delta": "partial"},
            {"type": "unknown.extension", "ignored": True},
        ])

        result = await UHPBackend().execute("interrupt", event_source=source, stream=stream)

        self.assertFalse(result.success)
        self.assertIn("ended before a terminal", result.error_message)
        self.assertEqual(stream.completed, [])
        self.assertEqual(stream.events[-1][0], "error")

    async def test_transport_interruption_does_not_report_success(self):
        callback_events = []
        source = FakeEvents(
            [{"type": "response.output_text.delta", "delta": "partial"}],
            error=RuntimeError("connection reset"),
        )

        result = await UHPBackend().execute(
            "interrupt", event_source=source, callback=callback_events.append
        )

        self.assertFalse(result.success)
        self.assertIn("UHP stream interrupted: connection reset", result.error_message)
        self.assertEqual([event["type"] for event in callback_events], ["token", "error"])


    async def test_active_stream_receives_translated_events(self):
        manager = StreamingManager()
        stream = await manager.create_stream("uhp-request")
        source = FakeEvents([
            {"type": "response.output_text.delta", "delta": "live"},
            {"type": "response.completed", "response": {"status": "completed"}},
        ])

        result = await UHPBackend().execute("live", event_source=source, stream=stream)

        queued = []
        while not stream.event_queue.empty():
            queued.append(await stream.event_queue.get())
        self.assertTrue(result.success)
        self.assertEqual(
            [event.event_type for event in queued],
            [StreamEventType.TOKEN, StreamEventType.COMPLETED],
        )
        self.assertEqual([event.data["token"] for event in queued if event.event_type == StreamEventType.TOKEN], ["live"])
        self.assertEqual(queued[-1].data["metadata"]["result"], {"status": "completed"})


if __name__ == "__main__":
    unittest.main()
