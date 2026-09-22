import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from hermes.backends.cost_tracker import BackendCostTracker
from hermes.backends.health_monitor import BackendHealthMonitor, HealthStatus
from hermes.config import Config
from hermes.database import Database


class UHPTestCase(unittest.TestCase):
    def make_config(self):
        config = Config()
        database_path = Path(self.tempdir.name) / "hermes.sqlite"
        config.set("database.path", str(database_path))
        config.set("backends.uhp.endpoint", "http://harness-router.test")
        config.set("backends.uhp.type", "uhp")
        config.set("backends.uhp.status", "active")
        config.set("backends.health_check_timeout", 1)
        Database(config).initialize()
        return config

    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()

    def tearDown(self):
        self.tempdir.cleanup()

    @patch("hermes.backends.health_monitor.requests.get")
    def test_uhp_health_uses_availability_request(self, get):
        get.return_value = Mock(status_code=200)
        monitor = BackendHealthMonitor(self.make_config())

        monitor._check_backend("uhp")

        get.assert_called_once_with(
            "http://harness-router.test/health", timeout=1
        )
        health = monitor.get_backend_health("uhp")
        self.assertEqual(health.status, HealthStatus.HEALTHY)
        self.assertEqual(health.metadata["availability"], "available")

    @patch("hermes.backends.health_monitor.requests.get")
    def test_uhp_http_error_is_unhealthy_with_status(self, get):
        get.return_value = Mock(status_code=503)
        monitor = BackendHealthMonitor(self.make_config())

        monitor._check_backend("uhp")

        health = monitor.get_backend_health("uhp")
        self.assertEqual(health.status, HealthStatus.UNHEALTHY)
        self.assertEqual(health.metadata["health_check_status_code"], 503)
        self.assertEqual(health.metadata["health_check_error"], "HTTP 503")

    @patch("hermes.backends.health_monitor.requests.get")
    def test_uhp_transport_error_is_unhealthy(self, get):
        import requests

        get.side_effect = requests.ConnectionError("router unavailable")
        monitor = BackendHealthMonitor(self.make_config())

        monitor._check_backend("uhp")

        health = monitor.get_backend_health("uhp")
        self.assertEqual(health.status, HealthStatus.UNHEALTHY)
        self.assertIn("router unavailable", health.metadata["health_check_error"])

    def test_uhp_execution_statuses_and_zero_cost(self):
        tracker = BackendCostTracker(self.make_config())
        tracker.record_request_cost(
            backend_name="uhp",
            input_tokens=12,
            output_tokens=8,
            session_id="session-ok",
            duration=1.2,
            status="completed",
            usage={"input_tokens": 12, "output_tokens": 8},
        )
        tracker.record_uhp_execution(
            session_id="session-failed", duration=0.4, status="failed"
        )
        tracker.record_uhp_execution(
            session_id="session-cancelled", duration=0.1, status="cancelled"
        )

        records = tracker.get_execution_records(backend_name="uhp")
        self.assertEqual([r["status"] for r in records], ["completed", "failed", "cancelled"])
        self.assertEqual(records[0]["session_id"], "session-ok")
        self.assertEqual(records[0]["usage"]["output_tokens"], 8)
        self.assertEqual(tracker.get_daily_cost(), 0.0)
        self.assertEqual(records[0]["cost_cents"], 0.0)

    def test_uhp_reported_cost_is_recorded(self):
        tracker = BackendCostTracker(self.make_config())

        record = tracker.record_uhp_execution(
            session_id="session-billed",
            duration_ms=250,
            status="completed",
            usage={"input_tokens": 10, "output_tokens": 20, "cost_cents": 2.5},
        )

        self.assertEqual(record["cost_cents"], 2.5)
        self.assertEqual(tracker.get_daily_cost(), 2.5)


if __name__ == "__main__":
    unittest.main()
