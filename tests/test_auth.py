import logging
import os
import sys
import tempfile
import threading
import unittest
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


class AuthTestCase(unittest.TestCase):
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

        self.client = app_module.app.test_client()
        self.client.environ_base["HTTP_HOST"] = "localhost"

    def get_csrf(self, path="/login"):
        self.client.get(path)
        return support.current_csrf(self.client)

    def register(self, **overrides):
        payload = {
            "full_name": "Test Student",
            "email": EMAIL,
            "password": PASSWORD,
            "confirm_password": PASSWORD,
            "csrf_token": self.get_csrf("/register"),
        }
        payload.update(overrides)
        return self.client.post("/register", data=payload, follow_redirects=False)

    def create_user(self):
        db_module.init_db(self.db_path)
        return auth_service.create_user(
            "Test Student", EMAIL, PASSWORD, db_path=self.db_path
        )

    def login(self, email=EMAIL, password=PASSWORD, next_url=""):
        payload = {
            "email": email,
            "password": password,
            "next": next_url,
            "csrf_token": self.get_csrf("/login"),
        }
        return self.client.post("/login", data=payload, follow_redirects=False)

    def test_login_and_register_pages_render_forms(self):
        login = self.client.get("/login")
        register = self.client.get("/register")
        self.assertEqual(login.status_code, 200)
        self.assertIn(b'name="email"', login.data)
        self.assertIn(b'name="password"', login.data)
        self.assertIn(b'name="csrf_token"', login.data)
        self.assertIn(b"Forgot password?", login.data)
        self.assertIn(b"/forgot-password", login.data)
        self.assertEqual(register.status_code, 200)
        self.assertIn(b'name="full_name"', register.data)
        self.assertIn(b'name="confirm_password"', register.data)

    def test_password_visibility_toggles_render_with_accessible_defaults(self):
        login = self.client.get("/login").get_data(as_text=True)
        register = self.client.get("/register").get_data(as_text=True)

        self.assertEqual(login.count('data-password-toggle'), 1)
        self.assertEqual(register.count('data-password-toggle'), 2)
        self.assertEqual(login.count('type="password"'), 1)
        self.assertEqual(register.count('type="password"'), 2)
        self.assertIn(
            'id="password" name="password" type="password"', login
        )
        self.assertIn(
            'id="confirm_password" name="confirm_password" type="password"',
            register,
        )
        self.assertIn('aria-controls="password"', login)
        self.assertIn('aria-label="Show password"', login)
        self.assertIn('aria-pressed="false"', login)
        self.assertIn('aria-controls="confirm_password"', register)
        self.assertIn('data-password-label="confirm password"', register)
        self.assertIn('aria-label="Show confirm password"', register)
        self.assertIn('aria-pressed="false"', register)

    def test_registration_creates_hashed_account_and_signs_in(self):
        response = self.register()
        self.assertEqual(response.status_code, 302)
        self.assertTrue(response.headers["Location"].endswith("/assistant"))

        user = auth_service.get_user_by_email(EMAIL, db_path=self.db_path)
        self.assertIsNotNone(user)
        self.assertEqual(user["full_name"], "Test Student")
        self.assertNotEqual(user["password_hash"], PASSWORD)
        self.assertTrue(
            auth_service.authenticate(EMAIL, PASSWORD, db_path=self.db_path)
        )
        with self.client.session_transaction() as session:
            self.assertEqual(session["user_id"], user["id"])
            self.assertTrue(session.get("_csrf_token"))

    def test_registration_sets_secure_session_cookie_flags(self):
        response = self.register()
        cookie_headers = [
            value
            for value in response.headers.getlist("Set-Cookie")
            if value.startswith("smartmail_session=")
        ]
        self.assertEqual(len(cookie_headers), 1)
        cookie = cookie_headers[0]
        self.assertIn("HttpOnly", cookie)
        self.assertIn("SameSite=Lax", cookie)
        self.assertIn("Expires=", cookie)

    def test_registration_rejects_duplicate_email_case_insensitively(self):
        self.register()
        self.client.post("/logout", headers=support.csrf_headers(self.client))
        response = self.register(email="STUDENT@EXAMPLE.COM")
        self.assertEqual(response.status_code, 400)
        self.assertIn(b"already exists", response.data)

    def test_registration_validation_errors(self):
        cases = (
            ({"full_name": ""}, b"full name"),
            ({"email": "not-an-email"}, b"valid email"),
            ({"password": "short", "confirm_password": "short"}, b"8 characters"),
            ({"confirm_password": "different-password"}, b"do not match"),
        )
        for overrides, message in cases:
            with self.subTest(overrides=overrides):
                response = self.register(**overrides)
                self.assertEqual(response.status_code, 400)
                self.assertIn(message, response.data)

    def test_login_with_valid_credentials(self):
        self.create_user()
        response = self.login()
        self.assertEqual(response.status_code, 302)
        with self.client.session_transaction() as session:
            self.assertIn("user_id", session)

    def test_login_rejects_bad_credentials(self):
        self.create_user()
        for password in ("wrong-password", ""):
            with self.subTest(password=password):
                response = self.login(password=password)
                self.assertEqual(response.status_code, 401)
                self.assertNotIn("Incorrect email or password", response.headers.get("Location", ""))
                self.assertIn(b"Incorrect email or password", response.data)
                with self.client.session_transaction() as session:
                    self.assertNotIn("user_id", session)

    def test_login_is_safe_against_open_redirects(self):
        self.create_user()
        for target in (
            "https://evil.example",
            "//evil.example",
            "http://evil.example/x",
            "/\\evil.example",
            "/\nevil.example",
        ):
            with self.subTest(target=target):
                response = self.login(next_url=target)
                self.assertEqual(response.status_code, 302)
                self.assertTrue(response.headers["Location"].startswith("/assistant"))

    def test_login_keeps_safe_next_path(self):
        self.create_user()
        response = self.login(next_url="/assistant?panel=calendar")
        self.assertTrue(response.headers["Location"].endswith("/assistant?panel=calendar"))

    def test_logout_requires_post_and_csrf_then_clears_session(self):
        self.create_user()
        self.login()
        get_response = self.client.get("/logout")
        self.assertEqual(get_response.status_code, 405)

        no_token = self.client.post("/logout")
        self.assertEqual(no_token.status_code, 403)
        with self.client.session_transaction() as session:
            self.assertIn("user_id", session)

        response = self.client.post(
            "/logout", headers=support.csrf_headers(self.client)
        )
        self.assertEqual(response.status_code, 302)
        with self.client.session_transaction() as session:
            self.assertNotIn("user_id", session)

    def test_assistant_redirects_to_login_with_next(self):
        response = self.client.get("/assistant")
        self.assertEqual(response.status_code, 302)
        self.assertIn("/login?next=", response.headers["Location"])

    def test_assistant_is_available_to_signed_in_user(self):
        self.create_user()
        self.login()
        response = self.client.get("/assistant")
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"emailInput", response.data)

    def test_analyze_requires_login_then_csrf(self):
        self.assertEqual(self.client.post("/analyze", json={"email": "Hi"}).status_code, 401)

        self.create_user()
        self.login()
        no_token = self.client.post(
            "/analyze", json={"email": "Hi", "provider": "demo"}
        )
        self.assertEqual(no_token.status_code, 403)
        self.assertIn("security token", no_token.get_json()["error"])

    def test_calendar_mutations_require_csrf(self):
        self.create_user()
        self.login()
        response = self.client.post(
            "/api/calendar/events",
            json={
                "title": "No token",
                "start_utc": "2030-10-21T09:00:00Z",
                "end_utc": "2030-10-21T10:00:00Z",
            },
        )
        self.assertEqual(response.status_code, 403)
        with self.client.session_transaction() as session:
            token = session["_csrf_token"]
        accepted = self.client.post(
            "/api/calendar/events",
            json={
                "title": "With token",
                "start_utc": "2030-10-21T09:00:00Z",
                "end_utc": "2030-10-21T10:00:00Z",
            },
            headers={"X-CSRF-Token": token},
        )
        self.assertEqual(accepted.status_code, 201)


if __name__ == "__main__":
    unittest.main()
