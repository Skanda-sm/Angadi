import json
import os
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

from django.conf import settings
from django.test import RequestFactory, TestCase, override_settings

from apps.core import clients
from apps.core.network import get_client_ip


class PWAAndSystemEndpointTests(TestCase):
    def test_pwa_shell_manifest_sw_icons_and_translations_served(self):
        res_index = self.client.get("/")
        self.assertEqual(res_index.status_code, 200)
        self.assertIn("Content-Security-Policy", res_index.headers)

        res_manifest = self.client.get("/manifest.webmanifest")
        self.assertEqual(res_manifest.status_code, 200)
        self.assertEqual(res_manifest["Content-Type"], "application/manifest+json")
        manifest = json.loads(b"".join(res_manifest.streaming_content).decode("utf-8"))
        self.assertEqual(manifest["display"], "standalone")
        self.assertEqual(manifest["start_url"], "/#/home")
        self.assertTrue(any(i["sizes"] == "192x192" for i in manifest["icons"]))
        self.assertTrue(any(i["sizes"] == "512x512" for i in manifest["icons"]))

        res_sw = self.client.get("/sw.js")
        self.assertEqual(res_sw.status_code, 200)
        self.assertIn("no-store", res_sw["Cache-Control"])
        sw_text = res_sw.content.decode("utf-8")
        self.assertIn("/api/", sw_text)
        # Dynamic cache version hash injected automatically
        self.assertNotIn("__SW_VERSION__", sw_text)

        for asset in [
            "/index.html",
            "/css/app.css",
            "/js/app.js",
            "/js/api.js",
            "/js/ui.js",
            "/js/pwa.js",
            "/js/voice.js",
            "/js/pages/auth.js",
            "/js/pages/home.js",
            "/js/pages/customers.js",
            "/js/pages/ledger.js",
            "/js/pages/reports.js",
            "/js/pages/transactions.js",
            "/js/pages/reminders.js",
            "/js/pages/staff.js",
            "/js/pages/settings.js",
            "/js/pages/account.js",
            "/js/pages/shops.js",
            "/js/pages/platform.js",
            "/js/pages/more.js",
            "/lang/en.json",
            "/lang/kn.json",
            "/lang/hi.json",
            "/icons/icon-192.png",
            "/icons/icon-512.png",
            "/icons/apple-touch-icon.png",
            "/icons/icon.svg",
        ]:
            r = self.client.get(asset)
            self.assertEqual(r.status_code, 200, f"Asset failed: {asset}")

    def test_frontend_security_no_innerhtml_and_mobile_touch_targets(self):
        frontend_dir = Path(settings.FRONTEND_DIR)
        for js_file in (frontend_dir / "js").rglob("*.js"):
            content = js_file.read_text(encoding="utf-8")
            self.assertNotIn(".innerHTML", content, f"Forbidden innerHTML in {js_file.name}")

        css_text = (frontend_dir / "css" / "app.css").read_text(encoding="utf-8")
        self.assertIn("min-height: 48px", css_text)
        self.assertIn("font-size: 1rem", css_text)

    def test_health_and_ready_headers(self):
        r_h = self.client.get("/api/v1/health")
        self.assertEqual(r_h.status_code, 200)
        self.assertEqual(r_h["Cache-Control"], "no-store")
        r_r = self.client.get("/api/v1/ready")
        self.assertEqual(r_r.status_code, 200)
        self.assertIn("sync_queue_pending", r_r.data)

    @override_settings(TRUSTED_PROXY_COUNT=1, TRUSTED_PROXY_IPS=["127.0.0.1"])
    def test_client_ip_ignores_spoofed_leftmost_xff(self):
        rf = RequestFactory()
        # Trusted proxy (127.0.0.1) appended real client IP 203.0.113.9 after spoofed 9.9.9.9
        req = rf.get("/", REMOTE_ADDR="127.0.0.1", HTTP_X_FORWARDED_FOR="9.9.9.9, 203.0.113.9")
        self.assertEqual(get_client_ip(req), "203.0.113.9")

        # Direct untrusted client sending X-Forwarded-For cannot spoof its IP
        req_untrusted = rf.get("/", REMOTE_ADDR="198.51.100.4", HTTP_X_FORWARDED_FOR="1.2.3.4")
        self.assertEqual(get_client_ip(req_untrusted), "198.51.100.4")

    def test_redis_retry_after_cooldown(self):
        clients.reset_client_caches()
        with override_settings(REDIS_URL="redis://127.0.0.1:6399/0"):
            with patch("redis.Redis.from_url", side_effect=ConnectionError("down")):
                self.assertIsNone(clients.get_redis())
                # Cooldown blocks immediate hammering
                self.assertLess(0, clients._redis_retry_after)

            # Simulate cooldown expiry -> retries and succeeds when Redis returns
            clients._redis_retry_after = 0.0
            fake_redis = type("FakeRedis", (), {"ping": lambda self: True})()
            with patch("redis.Redis.from_url", return_value=fake_redis):
                self.assertIs(clients.get_redis(), fake_redis)
        clients.reset_client_caches()

    def test_production_refuses_boot_with_insecure_default_keys(self):
        env = os.environ.copy()
        env["DJANGO_DEBUG"] = "False"
        env["DJANGO_SECRET_KEY"] = "dev-only-insecure-key"
        env["DJANGO_ALLOWED_HOSTS"] = "example.com"
        proc = subprocess.run(
            [sys.executable, "-c", "import django; django.setup()"],
            cwd=str(Path(settings.BASE_DIR)),
            env=env,
            capture_output=True,
            text=True,
        )
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("ImproperlyConfigured", proc.stderr)

    def test_render_hostname_and_database_url_parsed_cleanly(self):
        env = os.environ.copy()
        env["DJANGO_DEBUG"] = "False"
        env["DJANGO_SECRET_KEY"] = "test-only-random-secret-key-min-50-chars-long-0123456789"
        env["JWT_SIGNING_KEY"] = "test-only-jwt-signing-secret-min-32-chars-long-012345"
        env["RENDER"] = "true"
        env["RENDER_EXTERNAL_HOSTNAME"] = "angadi-khata.onrender.com"
        env["DATABASE_URL"] = "postgres://pguser:pgpass@pg.internal:5432/angadidb?sslmode=require"
        code = (
            "import django; from django.conf import settings; django.setup(); "
            "assert 'angadi-khata.onrender.com' in settings.ALLOWED_HOSTS; "
            "db = settings.DATABASES['default']; "
            "assert db['ENGINE'] == 'django.db.backends.postgresql'; "
            "assert db['NAME'] == 'angadidb' and db['HOST'] == 'pg.internal'; "
            "assert db['OPTIONS'].get('sslmode') == 'require'"
        )
        proc = subprocess.run(
            [sys.executable, "-c", code],
            cwd=str(Path(settings.BASE_DIR)),
            env=env,
            capture_output=True,
            text=True,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
