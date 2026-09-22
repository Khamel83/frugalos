import json
import os
import tempfile
import unittest
from pathlib import Path
from typing import Any

import yaml

from hermes.backends.uhp_client import (
    UHPClient,
    UHPConfig,
    UHPHTTPError,
    UHPRemoteError,
    UHPResponseError,
    UHPTransportError,
)
from hermes.config import Config


class FakeResponse:
    def __init__(self, status_code: int = 200, payload: Any = None, *, text: str = ""):
        self.status_code = status_code
        self._payload = payload
        self.text = text
        self.headers = {"UHP-Version": "2026-09-12"}

    def json(self):
        if isinstance(self._payload, Exception):
            raise self._payload
        return self._payload


class FakeTransport:
    def __init__(self, *responses: FakeResponse):
        self.responses = list(responses)
        self.calls = []

    def request(self, method: str, url: str, **kwargs: Any):
        self.calls.append((method, url, kwargs))
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response


class UHPClientTests(unittest.TestCase):
    def test_successful_session_task_and_cancel_requests(self):
        transport = FakeTransport(
            FakeResponse(payload={"session_id": "sess-1"}),
            FakeResponse(payload={"task_id": "task-1", "status": "accepted", "result": {"ok": True}}),
            FakeResponse(payload={"status": "cancelling"}),
        )
        client = UHPClient(
            config=UHPConfig(
                base_url="http://router.test",
                auth_token="token",
                connect_timeout=2,
                read_timeout=17,
                headers={"X-Client": "test"},
            ),
            transport=transport,
        )

        session_id = client.create_session({"harness_id": "hermes"})
        task_response = client.submit_task(session_id, "inspect the repository")
        cancel_response = client.cancel_session(session_id)

        self.assertEqual(session_id, "sess-1")
        self.assertEqual(task_response.task_id, "task-1")
        self.assertEqual(task_response.result, {"ok": True})
        self.assertEqual(cancel_response.status, "cancelling")
        self.assertEqual(transport.calls[0][0:2], ("POST", "http://router.test/v1/sessions"))
        self.assertEqual(transport.calls[1][1], "http://router.test/v1/sessions/sess-1/tasks")
        self.assertEqual(transport.calls[2][1], "http://router.test/v1/sessions/sess-1/cancel")
        self.assertEqual(transport.calls[0][2]["json"], {"harness_id": "hermes"})
        self.assertEqual(transport.calls[1][2]["json"], {"task": "inspect the repository"})
        self.assertEqual(transport.calls[0][2]["timeout"], (2, 17))
        self.assertEqual(transport.calls[0][2]["headers"]["Authorization"], "Bearer token")
        self.assertEqual(transport.calls[0][2]["headers"]["X-Client"], "test")

    def test_transport_failure_has_context(self):
        transport = FakeTransport(ConnectionError("router is unavailable"))
        client = UHPClient(base_url="http://router.test", transport=transport)

        with self.assertRaises(UHPTransportError) as raised:
            client.create_session()

        self.assertIn("create_session", str(raised.exception))
        self.assertEqual(raised.exception.url, "http://router.test/v1/sessions")
        self.assertIsInstance(raised.exception.cause, ConnectionError)

    def test_non_success_http_response_has_status_and_body(self):
        transport = FakeTransport(FakeResponse(503, {"message": "temporarily unavailable"}))
        client = UHPClient(base_url="http://router.test", transport=transport)

        with self.assertRaises(UHPHTTPError) as raised:
            client.create_session()

        self.assertEqual(raised.exception.status_code, 503)
        self.assertEqual(raised.exception.response_body, {"message": "temporarily unavailable"})
        self.assertIn("503", str(raised.exception))

    def test_invalid_json_is_a_response_error(self):
        transport = FakeTransport(FakeResponse(payload=ValueError("not JSON"), text="not JSON"))
        client = UHPClient(base_url="http://router.test", transport=transport)

        with self.assertRaises(UHPResponseError) as raised:
            client.create_session()

        self.assertIn("invalid JSON", str(raised.exception))
        self.assertEqual(raised.exception.payload, "not JSON")

    def test_missing_session_identifier_is_a_malformed_response(self):
        transport = FakeTransport(FakeResponse(payload={"status": "created"}))
        client = UHPClient(base_url="http://router.test", transport=transport)

        with self.assertRaises(UHPResponseError) as raised:
            client.create_session()

        self.assertIn("session identifier", str(raised.exception))
        self.assertEqual(raised.exception.payload, {"status": "created"})


    def test_remote_error_frame_is_decoded(self):
        transport = FakeTransport(
            FakeResponse(
                payload={
                    "error": {
                        "type": "invalid_request_error",
                        "code": "invalid_input",
                        "message": "input is required",
                        "param": "input",
                        "detail": {"expected": "string"},
                    }
                }
            )
        )
        client = UHPClient(base_url="http://router.test", transport=transport)

        with self.assertRaises(UHPRemoteError) as raised:
            client.submit_task("sess-1", {})

        error = raised.exception
        self.assertEqual(error.code, "invalid_input")
        self.assertEqual(error.error_type, "invalid_request_error")
        self.assertEqual(error.param, "input")
        self.assertEqual(error.detail, {"expected": "string"})
        self.assertIn("input is required", str(error))

    def test_environment_configuration_uses_repository_conventions(self):
        with tempfile.TemporaryDirectory() as directory:
            config_path = Path(directory) / "config.yaml"
            config_path.write_text(
                yaml.safe_dump(
                    {
                        "uhp": {
                            "base_url": "http://yaml.test",
                            "connect_timeout": 1,
                            "read_timeout": 2,
                        }
                    }
                )
            )
            names = {
                "HERMES_UHP_BASE_URL": os.environ.get("HERMES_UHP_BASE_URL"),
                "HERMES_UHP_AUTH_TOKEN": os.environ.get("HERMES_UHP_AUTH_TOKEN"),
                "HERMES_UHP_HEADERS": os.environ.get("HERMES_UHP_HEADERS"),
            }
            os.environ.update(
                {
                    "HERMES_UHP_BASE_URL": "http://env.test",
                    "HERMES_UHP_AUTH_TOKEN": "env-token",
                    "HERMES_UHP_HEADERS": json.dumps({"X-Trace": "trace-1"}),
                }
            )
            try:
                config = Config(str(config_path))
                settings = config.get_uhp_config()
            finally:
                for name, value in names.items():
                    if value is None:
                        os.environ.pop(name, None)
                    else:
                        os.environ[name] = value

        self.assertEqual(settings["base_url"], "http://env.test")
        self.assertEqual(settings["auth_token"], "env-token")
        self.assertEqual(settings["headers"], {"X-Trace": "trace-1"})
        self.assertEqual(settings["connect_timeout"], 1)
        self.assertEqual(settings["read_timeout"], 2)


if __name__ == "__main__":
    unittest.main()
