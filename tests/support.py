"""Shared helpers for authenticated Flask integration tests."""

import os
import sys

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

import auth_service
import db as db_module

TEST_CSRF_TOKEN = "test-csrf-token"


def add_user(
    db_path,
    email="student@example.com",
    full_name="Test Student",
    password_hash="unused-test-hash",
):
    db_module.init_db(db_path)
    connection = db_module.get_connection(db_path)
    try:
        with connection:
            cursor = connection.execute(
                "INSERT INTO users (full_name, email, password_hash) VALUES (?, ?, ?)",
                (full_name, auth_service.normalize_email(email), password_hash),
            )
            return cursor.lastrowid
    finally:
        connection.close()


def sign_in_client(client, user_id, csrf_token=TEST_CSRF_TOKEN):
    with client.session_transaction() as session:
        session["user_id"] = user_id
        session["_csrf_token"] = csrf_token
    client.environ_base["HTTP_X_CSRF_TOKEN"] = csrf_token
    return csrf_token


def authenticated_client(
    app_module,
    db_path,
    email="student@example.com",
    full_name="Test Student",
):
    client = app_module.app.test_client()
    user_id = add_user(db_path, email=email, full_name=full_name)
    sign_in_client(client, user_id)
    return client, user_id


def create_account(db_path, email="person@example.com", password="correct-horse"):
    return auth_service.create_user(
        "SmartMail User", email, password, db_path=db_path
    )


def current_csrf(client):
    with client.session_transaction() as session:
        return session.get("_csrf_token")


def csrf_headers(client):
    token = current_csrf(client) or TEST_CSRF_TOKEN
    return {"X-CSRF-Token": token}
