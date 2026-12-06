#!/usr/bin/env python3
"""Tests for the Flask web application (Phase A2, dryrun mode)."""
import json
import os
import shutil
import sys
import tempfile
import unittest

WEBUI_DIR = os.path.join(os.path.dirname(__file__), "..")
sys.path.insert(0, os.path.join(WEBUI_DIR, "app"))

os.environ["HP_UI_MODE"] = "dryrun"


class WebTestCase(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.mkdtemp()
        import app as webapp
        webapp.DATA_DIR = self.tmpdir
        webapp.ADMIN_FILE = os.path.join(self.tmpdir, "admin.json")
        webapp.SETTINGS_FILE = os.path.join(self.tmpdir, "appliance.json")
        webapp.PENDING_FILE = os.path.join(self.tmpdir, "pending.json")
        webapp.CURRENT_DIR = os.path.join(self.tmpdir, "current")
        webapp.app.config["TESTING"] = True
        webapp.app.config["WTF_CSRF_ENABLED"] = False
        self.app = webapp.app
        self.webapp = webapp
        self.client = self.app.test_client()

    def tearDown(self):
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    def _get_csrf(self):
        with self.client.session_transaction() as sess:
            import secrets
            sess["_csrf"] = secrets.token_hex(32)
            return sess["_csrf"]

    def _create_admin(self, username="labtech", password="a-very-long-password-123"):
        csrf = self._get_csrf()
        return self.client.post("/firstrun", data={
            "username": username,
            "password": password,
            "password2": password,
            "_csrf": csrf,
        }, follow_redirects=True)

    def _login(self, username="labtech", password="a-very-long-password-123"):
        self._create_admin(username, password)
        with self.client.session_transaction() as sess:
            sess.clear()
        csrf = self._get_csrf()
        return self.client.post("/login", data={
            "username": username,
            "password": password,
            "_csrf": csrf,
        }, follow_redirects=True)


class TestFirstRun(WebTestCase):
    def test_redirect_to_firstrun(self):
        resp = self.client.get("/")
        self.assertEqual(resp.status_code, 302)
        self.assertIn("/firstrun", resp.headers["Location"])

    def test_firstrun_page_loads(self):
        resp = self.client.get("/firstrun")
        self.assertEqual(resp.status_code, 200)
        self.assertIn(b"Set up the appliance", resp.data)

    def test_create_admin_success(self):
        resp = self._create_admin()
        self.assertEqual(resp.status_code, 200)
        self.assertIn(b"Status", resp.data)
        self.assertTrue(os.path.isfile(self.webapp.ADMIN_FILE))

    def test_create_admin_reserved_name(self):
        csrf = self._get_csrf()
        resp = self.client.post("/firstrun", data={
            "username": "admin",
            "password": "a-very-long-password-123",
            "password2": "a-very-long-password-123",
            "_csrf": csrf,
        })
        self.assertEqual(resp.status_code, 200)
        self.assertIn(b"not allowed", resp.data)

    def test_create_admin_short_password(self):
        csrf = self._get_csrf()
        resp = self.client.post("/firstrun", data={
            "username": "labtech",
            "password": "short",
            "password2": "short",
            "_csrf": csrf,
        })
        self.assertEqual(resp.status_code, 200)
        self.assertIn(b"at least 15", resp.data)

    def test_create_admin_mismatch(self):
        csrf = self._get_csrf()
        resp = self.client.post("/firstrun", data={
            "username": "labtech",
            "password": "a-very-long-password-123",
            "password2": "different-password-00000",
            "_csrf": csrf,
        })
        self.assertEqual(resp.status_code, 200)
        self.assertIn(b"do not match", resp.data)

    def test_firstrun_blocked_after_setup(self):
        self._create_admin()
        resp = self.client.get("/firstrun")
        self.assertEqual(resp.status_code, 302)
        self.assertIn("/login", resp.headers["Location"])


class TestLogin(WebTestCase):
    def test_login_success(self):
        resp = self._login()
        self.assertEqual(resp.status_code, 200)
        self.assertIn(b"Status", resp.data)

    def test_login_wrong_password(self):
        self._create_admin()
        with self.client.session_transaction() as sess:
            sess.clear()
        csrf = self._get_csrf()
        resp = self.client.post("/login", data={
            "username": "labtech",
            "password": "wrong-password-00000000",
            "_csrf": csrf,
        })
        self.assertEqual(resp.status_code, 200)
        self.assertIn(b"Wrong", resp.data)

    def test_logout(self):
        self._login()
        csrf = self._get_csrf()
        resp = self.client.post("/logout", data={"_csrf": csrf})
        self.assertEqual(resp.status_code, 302)
        self.assertIn("/login", resp.headers["Location"])


class TestCSRF(WebTestCase):
    def test_post_without_csrf_rejected(self):
        self._login()
        resp = self.client.post("/decoy", data={"hostname": "test"})
        self.assertEqual(resp.status_code, 403)


class TestPages(WebTestCase):
    def setUp(self):
        super().setUp()
        self._login()

    def test_status_page(self):
        resp = self.client.get("/status")
        self.assertEqual(resp.status_code, 200)
        self.assertIn(b"Status", resp.data)
        self.assertIn(b"sample data", resp.data)

    def test_decoy_page(self):
        resp = self.client.get("/decoy")
        self.assertEqual(resp.status_code, 200)
        self.assertIn(b"Decoy identity", resp.data)
        self.assertIn(b"Linux Server", resp.data)

    def test_alerts_page(self):
        resp = self.client.get("/alerts")
        self.assertEqual(resp.status_code, 200)
        self.assertIn(b"Alerts", resp.data)

    def test_network_page(self):
        resp = self.client.get("/network")
        self.assertEqual(resp.status_code, 200)
        self.assertIn(b"Network", resp.data)

    def test_advanced_page(self):
        resp = self.client.get("/advanced")
        self.assertEqual(resp.status_code, 200)
        self.assertIn(b"Advanced", resp.data)

    def test_unauthenticated_redirects(self):
        with self.client.session_transaction() as sess:
            sess.clear()
        for path in ["/status", "/decoy", "/alerts", "/network", "/advanced"]:
            resp = self.client.get(path)
            self.assertEqual(resp.status_code, 302, f"{path} should redirect")
            self.assertIn("/login", resp.headers["Location"])


class TestDecoyWorkflow(WebTestCase):
    def setUp(self):
        super().setUp()
        self._login()

    def test_review_and_apply(self):
        csrf = self._get_csrf()
        resp = self.client.post("/decoy", data={
            "role": "linux_server",
            "hostname": "FILESVR",
            "domain": "corp.local",
            "address": "192.168.10.20/24",
            "gateway": "192.168.10.1",
            "svc_ssh_on": "1",
            "svc_ssh_port": "22",
            "svc_http_on": "1",
            "svc_http_port": "80",
            "svc_https_on": "1",
            "svc_https_port": "443",
            "svc_rsync_on": "1",
            "svc_rsync_port": "873",
            "svc_postgres_on": "1",
            "svc_postgres_port": "5432",
            "action": "review",
            "_csrf": csrf,
        }, follow_redirects=False)
        self.assertEqual(resp.status_code, 302)
        self.assertIn("/review", resp.headers["Location"])

        resp = self.client.get("/review")
        self.assertEqual(resp.status_code, 200)
        self.assertIn(b"Review changes", resp.data)

        csrf = self._get_csrf()
        resp = self.client.post("/review/apply", data={"_csrf": csrf}, follow_redirects=True)
        self.assertEqual(resp.status_code, 200)
        self.assertIn(b"Applied", resp.data)


class TestAgentEndpoints(WebTestCase):
    def test_agent_pull_skips_login_in_dryrun(self):
        resp = self.client.get("/agent/trapster.generated.conf")
        self.assertEqual(resp.status_code, 503)

    def test_agent_result_skips_csrf_in_dryrun(self):
        resp = self.client.post("/agent/result", json={"status": "ok"})
        self.assertEqual(resp.status_code, 503)


class TestSecurityHeaders(WebTestCase):
    def test_headers_present(self):
        self._login()
        resp = self.client.get("/status")
        self.assertIn("X-Content-Type-Options", resp.headers)
        self.assertEqual(resp.headers["X-Content-Type-Options"], "nosniff")
        self.assertIn("X-Frame-Options", resp.headers)
        self.assertEqual(resp.headers["X-Frame-Options"], "DENY")
        self.assertIn("Cache-Control", resp.headers)
        self.assertEqual(resp.headers["Cache-Control"], "no-store")


if __name__ == "__main__":
    unittest.main()
