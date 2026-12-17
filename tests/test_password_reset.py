import logging
import os
import sys
import tempfile
import threading
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

with mock.patch.object(threading, "Thread"):
    import app as app_module

import auth_service
import db as db_module
import support

logging.disable(logging.CRITICAL)

EMAIL = "student@example.com"
PASSWORD = "correct-horse-battery"
NEW_PASSWORD = "brand-new-secret"


class PasswordResetTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db_path = os.path.join(self.tmp.name, "app.db")

        path_patch = mock.patch.object(app_module, "CALENDAR_DB_PATH", self.db_path)
        path_patch.start()
        self.addCleanup(path_patch.stop)

        init_patch = mock.patch.object(app_module, "_initialized_databases", set())
        init_patch.start()
        self.addCleanup(init_patch.stop)

        self.sent = []

        def fake_send(email, code, expires_minutes):
            self.sent.append((email, code, expires_minutes))
            return True

        sender_patch = mock.patch.object(
            app_module.email_service,
            "send_password_reset_code",
            side_effect=fake_send,
        )
        sender_patch.start()
        self.addCleanup(sender_patch.stop)

        db_module.init_db(self.db_path)
        support.create_account(self.db_path, email=EMAIL, password=PASSWORD)

        self.client = app_module.app.test_client()
        self.client.environ_base["HTTP_HOST"] = "localhost"

    def get_csrf(self, path="/forgot-password"):
        self.client.get(path)
        return support.current_csrf(self.client)

    def request_code(self, email=EMAIL, csrf=True):
        payload = {"email": email}
        if csrf:
            payload["csrf_token"] = self.get_csrf("/forgot-password")
        return self.client.post(
            "/forgot-password", data=payload, follow_redirects=False
        )

    def submit_reset(
        self,
        code,
        password=NEW_PASSWORD,
        confirm_password=NEW_PASSWORD,
        csrf=True,
    ):
        payload = {
            "code": code,
            "password": password,
            "confirm_password": confirm_password,
        }
        if csrf:
            payload["csrf_token"] = self.get_csrf("/reset-password")
        return self.client.post(
            "/reset-password", data=payload, follow_redirects=False
        )

    def code_rows(self):
        connection = db_module.get_connection(self.db_path)
        try:
            return [
                dict(row)
                for row in connection.execute(
                    "SELECT * FROM password_reset_codes ORDER BY id"
                )
            ]
        finally:
            connection.close()

    def expire_latest_code(self):
        connection = db_module.get_connection(self.db_path)
        try:
            with connection:
                connection.execute(
                    "UPDATE password_reset_codes SET expires_at = ?",
                    ((datetime.now(timezone.utc) - timedelta(minutes=1)).strftime(
                        "%Y-%m-%dT%H:%M:%SZ"
                    ),),
                )
        finally:
            connection.close()

    def test_forgot_and_reset_pages_render_forms(self):
        forgot = self.client.get("/forgot-password")
        self.assertEqual(forgot.status_code, 200)
        self.assertIn(b'name="email"', forgot.data)
        self.assertIn(b'name="csrf_token"', forgot.data)

        self.request_code()
        reset = self.client.get("/reset-password")
        self.assertEqual(reset.status_code, 200)
        self.assertIn(b'name="code"', reset.data)
        self.assertIn(b'name="password"', reset.data)
        self.assertIn(b'name="confirm_password"', reset.data)
        self.assertIn(b"autocomplete=\"one-time-code\"", reset.data)
        self.assertIn(b"st*****@example.com", reset.data)
        self.assertEqual(reset.get_data(as_text=True).count("data-password-toggle"), 2)

    def test_known_email_creates_hashed_code_and_sends_otp(self):
        response = self.request_code()
        self.assertEqual(response.status_code, 302)
        self.assertTrue(response.headers["Location"].endswith("/reset-password"))

        rows = self.code_rows()
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual(row["attempts"], 0)
        self.assertIsNone(row["consumed_at"])
        self.assertIn("$", row["code_hash"])

        self.assertEqual(len(self.sent), 1)
        sent_email, sent_code, expires = self.sent[0]
        self.assertEqual(sent_email, EMAIL)
        self.assertEqual(expires, auth_service.RESET_CODE_TTL_MINUTES)
        self.assertNotEqual(row["code_hash"], sent_code)
        self.assertNotIn(sent_code, row["code_hash"])

        with self.client.session_transaction() as session:
            self.assertEqual(session.get("_password_reset_email"), EMAIL)

    def test_unknown_email_is_indistinguishable(self):
        response = self.request_code(email="nobody@example.com")
        self.assertEqual(response.status_code, 302)
        self.assertTrue(response.headers["Location"].endswith("/reset-password"))
        self.assertEqual(self.code_rows(), [])
        self.assertEqual(self.sent, [])

        page = self.client.get("/reset-password", follow_redirects=True)
        self.assertEqual(page.status_code, 200)
        self.assertIn(b"If that email is registered", page.data)
        self.assertIn(b"no****@example.com", page.data)

    def test_csrf_is_required_for_both_steps(self):
        blocked = self.request_code(csrf=False)
        self.assertEqual(blocked.status_code, 403)
        self.assertEqual(self.code_rows(), [])

        self.request_code()
        blocked = self.submit_reset("123456", csrf=False)
        self.assertEqual(blocked.status_code, 403)
        self.assertTrue(
            auth_service.authenticate(EMAIL, PASSWORD, db_path=self.db_path)
        )
        self.assertIsNone(self.code_rows()[0]["consumed_at"])

    def test_successful_reset_updates_password_and_consumes_code(self):
        self.request_code()
        code = self.sent[0][1]

        response = self.submit_reset(code)
        self.assertEqual(response.status_code, 302)
        self.assertTrue(response.headers["Location"].endswith("/login"))

        self.assertIsNone(
            auth_service.authenticate(EMAIL, PASSWORD, db_path=self.db_path)
        )
        user = auth_service.authenticate(EMAIL, NEW_PASSWORD, db_path=self.db_path)
        self.assertIsNotNone(user)
        self.assertIsNotNone(self.code_rows()[0]["consumed_at"])

        login_page = self.client.get("/login")
        token = support.current_csrf(self.client)
        signed_in = self.client.post(
            "/login",
            data={
                "email": EMAIL,
                "password": NEW_PASSWORD,
                "csrf_token": token,
            },
        )
        self.assertEqual(login_page.status_code, 200)
        self.assertEqual(signed_in.status_code, 302)
        with self.client.session_transaction() as session:
            self.assertEqual(session.get("user_id"), user["id"])

    def test_code_is_single_use(self):
        self.request_code()
        code = self.sent[0][1]
        self.submit_reset(code)
        with self.assertRaises(auth_service.AuthError):
            auth_service.reset_password_with_code(
                EMAIL,
                code,
                "another-secret",
                "another-secret",
                db_path=self.db_path,
            )

    def test_wrong_code_counts_attempts_then_locks(self):
        self.request_code()
        correct = self.sent[0][1]
        wrong = "000000" if correct != "000000" else "111111"

        for attempt in range(1, auth_service.RESET_CODE_MAX_ATTEMPTS):
            response = self.submit_reset(wrong)
            self.assertEqual(response.status_code, 400)
            self.assertIn(b"incorrect", response.data)
            self.assertEqual(self.code_rows()[0]["attempts"], attempt)

        locked = self.submit_reset(wrong)
        self.assertEqual(locked.status_code, 400)
        self.assertIn(b"Too many incorrect attempts", locked.data)
        self.assertEqual(
            self.code_rows()[0]["attempts"], auth_service.RESET_CODE_MAX_ATTEMPTS
        )

        correct_after_lock = self.submit_reset(correct)
        self.assertEqual(correct_after_lock.status_code, 400)
        self.assertTrue(
            auth_service.authenticate(EMAIL, PASSWORD, db_path=self.db_path)
        )

    def test_expired_code_is_rejected(self):
        self.request_code()
        code = self.sent[0][1]
        self.expire_latest_code()

        response = self.submit_reset(code)
        self.assertEqual(response.status_code, 400)
        self.assertIn(b"expired", response.data)
        self.assertTrue(
            auth_service.authenticate(EMAIL, PASSWORD, db_path=self.db_path)
        )

    def test_resend_is_cooled_down_per_account(self):
        self.request_code()
        first_code = self.sent[0][1]
        self.request_code()

        self.assertEqual(len(self.sent), 1)
        self.assertEqual(len(self.code_rows()), 1)
        self.assertIsNone(self.code_rows()[0]["consumed_at"])

        connection = db_module.get_connection(self.db_path)
        try:
            with connection:
                connection.execute(
                    "UPDATE password_reset_codes SET created_at = ?",
                    ((datetime.now(timezone.utc) - timedelta(seconds=61)).strftime(
                        "%Y-%m-%dT%H:%M:%SZ"
                    ),),
                )
        finally:
            connection.close()

        self.request_code()
        self.assertEqual(len(self.sent), 2)
        self.assertNotEqual(self.sent[0][1], self.sent[1][1])
        rows = self.code_rows()
        self.assertEqual(len(rows), 2)
        self.assertIsNotNone(rows[0]["consumed_at"])
        self.assertIsNone(rows[1]["consumed_at"])
        self.assertNotEqual(first_code, self.sent[1][1])

    def test_password_policy_is_enforced(self):
        self.request_code()
        code = self.sent[0][1]

        short = self.submit_reset(code, password="short", confirm_password="short")
        self.assertEqual(short.status_code, 400)
        self.assertIn(b"8 characters", short.data)

        mismatch = self.submit_reset(
            code, password=NEW_PASSWORD, confirm_password="different-secret"
        )
        self.assertEqual(mismatch.status_code, 400)
        self.assertIn(b"do not match", mismatch.data)

        self.assertTrue(
            auth_service.authenticate(EMAIL, PASSWORD, db_path=self.db_path)
        )
        self.assertEqual(self.code_rows()[0]["attempts"], 0)

        success = self.submit_reset(code)
        self.assertEqual(success.status_code, 302)
        self.assertIsNotNone(
            auth_service.authenticate(EMAIL, NEW_PASSWORD, db_path=self.db_path)
        )

    def test_reset_page_requires_started_flow(self):
        response = self.client.get("/reset-password")
        self.assertEqual(response.status_code, 302)
        self.assertTrue(
            response.headers["Location"].endswith("/forgot-password")
        )

    def test_expired_and_cooldown_statuses_use_injected_clock(self):
        start = datetime(2030, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
        result = auth_service.request_password_reset(
            EMAIL, db_path=self.db_path, now=start
        )
        self.assertEqual(result["status"], "sent")

        cooling = auth_service.request_password_reset(
            EMAIL, db_path=self.db_path, now=start + timedelta(seconds=30)
        )
        self.assertEqual(cooling["status"], "cooldown")
        self.assertGreater(cooling["retry_after"], 0)

        later = auth_service.request_password_reset(
            EMAIL, db_path=self.db_path, now=start + timedelta(seconds=61)
        )
        self.assertEqual(later["status"], "sent")

        expired = auth_service.verify_password_reset_code(
            EMAIL,
            later["code"],
            db_path=self.db_path,
            now=start + timedelta(minutes=12),
        )
        self.assertEqual(expired["status"], "expired")


if __name__ == "__main__":
    unittest.main()
