"""A forgotten template placeholder must never become a live secret on a public server."""
import os
import subprocess
import sys
from io import StringIO
from unittest import mock

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import TestCase

PROJECT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


class PlaceholderTests(TestCase):
    def test_placeholder_demo_passwords_create_no_account(self):
        for password in ("change-me-demo", "CHANGE-ME", "Change-Me-Please", ""):
            with self.subTest(password=password), mock.patch.dict(os.environ, {"DEMO_USERNAME": "placeholder_user", "DEMO_PASSWORD": password, "SEED_DEMO": "0"}):
                call_command("bootstrap_demo", stdout=StringIO())
                self.assertFalse(get_user_model().objects.filter(username="placeholder_user").exists())

    def test_a_real_demo_password_creates_the_account(self):
        with mock.patch.dict(os.environ, {"DEMO_USERNAME": "real_user", "DEMO_PASSWORD": "a-genuine-passphrase-9", "SEED_DEMO": "0"}):
            call_command("bootstrap_demo", stdout=StringIO())
        self.assertTrue(get_user_model().objects.filter(username="real_user").exists())

    def test_production_refuses_to_start_with_a_placeholder_secret_key(self):
        base = {k: v for k, v in os.environ.items() if not k.startswith("DJANGO_")}
        for key in ("CHANGE-ME", "change-me", ""):
            with self.subTest(key=key):
                env = {**base, "DJANGO_SETTINGS_MODULE": "config.settings", "DJANGO_DEBUG": "0", "DJANGO_SECRET_KEY": key}
                result = subprocess.run([sys.executable, "-c", "import config.settings"], cwd=PROJECT, env=env, capture_output=True, text=True)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("DJANGO_SECRET_KEY", result.stderr)

    def test_production_starts_with_a_real_secret_key(self):
        base = {k: v for k, v in os.environ.items() if not k.startswith("DJANGO_")}
        env = {**base, "DJANGO_SETTINGS_MODULE": "config.settings", "DJANGO_DEBUG": "0", "DJANGO_SECRET_KEY": "x" * 60}
        result = subprocess.run([sys.executable, "-c", "import config.settings"], cwd=PROJECT, env=env, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
