"""Health endpoints and the deployment settings they depend on."""
from unittest import mock

from django.db import OperationalError
from django.test import TestCase, override_settings


class HealthTests(TestCase):
    def test_live_needs_nothing(self):
        r = self.client.get("/health/live/")
        self.assertEqual((r.status_code, r.content), (200, b"ok"))
        self.assertEqual(self.client.get("/healthz").status_code, 200)

    def test_ready_reports_database_and_postgis(self):
        r = self.client.get("/health/ready/")
        self.assertEqual(r.status_code, 200)
        body = r.json()
        self.assertEqual((body["status"], body["database"]), ("ok", "up"))
        self.assertRegex(body["postgis"], r"^\d+\.\d+")

    def test_ready_is_503_when_the_database_is_down(self):
        with mock.patch("config.health.connection.cursor", side_effect=OperationalError("down")):
            r = self.client.get("/health/ready/")
        self.assertEqual(r.status_code, 503)
        self.assertEqual(r.json()["database"], "down")
        self.assertNotIn("down'", r.content.decode())   # exception text is not leaked, only its type

    def test_probes_work_over_plain_http_even_when_https_is_enforced(self):
        # With SECURE_SSL_REDIRECT on, ordinary pages redirect, but the in-container probes must not.
        with override_settings(SECURE_SSL_REDIRECT=True):
            self.assertEqual(self.client.get("/health/ready/").status_code, 200)
            self.assertEqual(self.client.get("/health/live/").status_code, 200)
            self.assertEqual(self.client.get("/").status_code, 301)

    def test_loopback_host_is_always_allowed_for_the_probe(self):
        from django.conf import settings
        self.assertTrue({"localhost", "127.0.0.1"} <= set(settings.ALLOWED_HOSTS))
