import unittest
from dataclasses import dataclass

from frugalos.copilot_adapter import (
    CopilotAdapter,
    CopilotExecutionFailure,
    CopilotExecutionRequest,
)


@dataclass
class FakeMessage:
    role: str
    content: str


@dataclass
class FakeRequest:
    messages: tuple[FakeMessage, ...]
    session_id: str | None = None
    output_format: str = ""


@dataclass
class FakeEvent:
    type: str
    content: str | None = None
    usage: dict | None = None
    session_id: str | None = None
    data: object | None = None
    message: str | None = None


class FakeSession:
    session_id = "session-7"

    def __init__(self, response):
        self.response = response

    def send(self, request):
        self.request = request
        return self.response


class FakeClient:
    Message = FakeMessage
    Request = FakeRequest

    def __init__(self, response):
        self.session = FakeSession(response)
        self.request = None

    def create_session(self, request):
        self.request = request
        return self.session


class CopilotAdapterTests(unittest.TestCase):
    def request(self):
        return CopilotExecutionRequest(
            goal="Extract the vendor",
            context="Receipt text",
            constraints="Never invent a vendor.",
            output_format='JSON with a "vendor" string.',
        )

    def test_request_translates_all_runner_inputs_into_typed_messages(self):
        client = FakeClient(FakeEvent("assistant.message", "Acme", {"input_tokens": 4}))
        result = CopilotAdapter(client).execute(self.request())

        self.assertTrue(result.success)
        self.assertIsInstance(client.request, FakeRequest)
        self.assertEqual([message.role for message in client.request.messages], ["system", "user"])
        self.assertIn("Never invent a vendor.", client.request.messages[0].content)
        user_content = client.request.messages[1].content
        self.assertIn("Extract the vendor", user_content)
        self.assertIn("Receipt text", user_content)
        self.assertIn('JSON with a "vendor" string.', user_content)

    def test_streamed_events_and_direct_final_response_normalize_identically(self):
        usage = {"input_tokens": 4, "output_tokens": 2}
        direct = CopilotAdapter(FakeClient(FakeEvent("assistant.message", "Acme", usage))).execute(
            self.request()
        )
        streamed = CopilotAdapter(
            FakeClient(
                [
                    FakeEvent("assistant.message_delta", "A"),
                    FakeEvent("assistant.message_delta", "cme"),
                    FakeEvent("assistant.message", "Acme", usage, session_id="session-7"),
                ]
            )
        ).execute(self.request())

        self.assertTrue(direct.success)
        self.assertTrue(streamed.success)
        self.assertEqual(direct.output, streamed.output)
        self.assertEqual(direct.usage, streamed.usage)
        self.assertEqual(streamed.session_id, "session-7")
        self.assertIsInstance(streamed.latency_s, float)

    def test_streamed_chunks_are_assembled_when_final_event_has_no_content(self):
        usage = {"input_tokens": 4, "output_tokens": 2}
        result = CopilotAdapter(
            FakeClient(
                [
                    FakeEvent("assistant.message_delta", "A"),
                    FakeEvent("assistant.message_delta", "cme"),
                    FakeEvent("assistant.message", usage=usage, session_id="session-7"),
                ]
            )
        ).execute(self.request())

        self.assertTrue(result.success)
        self.assertEqual(result.output, "Acme")
        self.assertEqual(result.usage, usage)
        self.assertEqual(result.session_id, "session-7")

    def test_missing_interrupted_and_malformed_final_outputs_are_typed_failures(self):
        cases = [
            ([FakeEvent("assistant.message_delta", "partial")], "missing_final_output"),
            ([FakeEvent("session.interrupted", message="stopped")], "interrupted"),
            ([FakeEvent("assistant.message", content=None)], "malformed_final_output"),
        ]
        for response, code in cases:
            with self.subTest(code=code):
                result = CopilotAdapter(FakeClient(response)).execute(self.request())
                self.assertFalse(result.success)
                self.assertIsNone(result.output)
                self.assertIsInstance(result.failure, CopilotExecutionFailure)
                self.assertEqual(result.failure.code, code)

    def test_direct_interrupted_and_malformed_responses_are_typed_failures(self):
        cases = [
            (FakeEvent("session.interrupted", message="stopped"), "interrupted"),
            (FakeEvent("assistant.message", content=None), "malformed_final_output"),
        ]
        for response, code in cases:
            with self.subTest(code=code):
                result = CopilotAdapter(FakeClient(response)).execute(self.request())
                self.assertFalse(result.success)
                self.assertIsInstance(result.failure, CopilotExecutionFailure)
                self.assertEqual(result.failure.code, code)


    def test_direct_final_response_with_complete_type_word_is_accepted(self):
        result = CopilotAdapter(
            FakeClient(FakeEvent("copilot.complete", "Acme", {"input_tokens": 4}))
        ).execute(self.request())

        self.assertTrue(result.success)
        self.assertEqual(result.output, "Acme")
        self.assertEqual(result.usage, {"input_tokens": 4})

    def test_stream_ending_in_terminal_complete_event_normalizes(self):
        usage = {"input_tokens": 4, "output_tokens": 2}
        result = CopilotAdapter(
            FakeClient(
                [
                    FakeEvent("assistant.message_delta", "A"),
                    FakeEvent("assistant.message_delta", "cme"),
                    FakeEvent("copilot.complete", "Acme", usage, session_id="session-7"),
                ]
            )
        ).execute(self.request())

        self.assertTrue(result.success)
        self.assertEqual(result.output, "Acme")
        self.assertEqual(result.usage, usage)
        self.assertEqual(result.session_id, "session-7")

    def test_sdk_objects_do_not_escape_result(self):
        result = CopilotAdapter(
            FakeClient(
                [
                    FakeEvent("assistant.message", "Acme", {"nested": FakeEvent("usage", "ignored")})
                ]
            )
        ).execute(self.request())

        self.assertEqual(result.output, "Acme")
        self.assertIsInstance(result.usage, dict)
        self.assertNotIsInstance(result.usage.get("nested"), FakeEvent)


if __name__ == "__main__":
    unittest.main()
